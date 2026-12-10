"""供给层错误与 reason 词表（计划书 §7.2：**零新增错误码**）。

分工：`errors.ProvisionError` 负责「reason → 既有 err_code + HTTP 状态」的映射，
manifest/lock 模块自己的异常（`ManifestError` / `LockError`）也按同一张表映射，
所以 T9 的 API 层只需要 `error_code_for(reason)` 一个入口，不必认识每个异常类。

设计约束：

- reason 是**细分机读值**，进 `details.reason`；错误码表（14 + 7）冻结，不新增；
- §7.2 的 9 个场景一条不差地写进 `ERROR_CODES`，其余是本层内部的细分
  （`extract_failed` / `probe_failed` / `tofu_mismatch` …），一律映射到
  `internal_error`(500) 或 `browser_launch_failed`(502)；
- 未登记的 reason 兜底 `internal_error`(500)：宁可 500 也不要抛 KeyError；
- 异常只带数据、不做 IO、不打日志（日志由调用点决定，测试才好断言）。
"""

from __future__ import annotations

from collections.abc import Mapping

__all__ = [
    "DEFAULT_ERROR_CODE",
    "DEFAULT_HTTP_STATUS",
    "ERROR_CODES",
    "REASONS",
    "BrowserNotInstalled",
    "ChecksumMismatch",
    "DiskFull",
    "DownloadError",
    "ExtractError",
    "InstallInProgress",
    "InvalidArtifact",
    "LeaseHeld",
    "OfflineArtifactMissing",
    "ProbeFailed",
    "ProvisionError",
    "UnsupportedPlatform",
    "VersionNotInstalled",
    "error_code_for",
    "http_status_for",
    "reason_details",
]

#: 未登记 reason 的兜底（§7.2：下载/磁盘/摘要一类失败都归 internal_error）。
DEFAULT_ERROR_CODE: str = "internal_error"
DEFAULT_HTTP_STATUS: int = 500

#: reason → (既有 err_code, HTTP 状态)。前 9 条与计划书 §7.2 表格逐字一致。
ERROR_CODES: dict[str, tuple[str, int]] = {
    # —— §7.2 场景表 ——
    "browser_not_installed": ("browser_launch_failed", 502),
    "browser_broken": ("browser_launch_failed", 502),
    "unsupported_platform": ("invalid_spec", 400),
    "install_in_progress": ("queue_full", 429),
    "download_failed": ("internal_error", 500),
    "checksum_mismatch": ("internal_error", 500),
    "disk_full": ("internal_error", 500),
    "offline_artifact_missing": ("internal_error", 500),
    "lease_held": ("instance_conflict", 409),
    # —— 供给层内部细分（仍落在既有错误码上） ——
    "extract_failed": ("internal_error", 500),
    "invalid_artifact": ("internal_error", 500),
    "artifact_missing": ("internal_error", 500),
    "probe_failed": ("browser_launch_failed", 502),
    "version_not_installed": ("browser_launch_failed", 502),
    "version_not_in_lock": ("invalid_spec", 400),
    "lock_missing": ("internal_error", 500),
    "lock_schema_mismatch": ("internal_error", 500),
    "manifest_corrupt": ("internal_error", 500),
    "manifest_schema_mismatch": ("internal_error", 500),
    "tofu_mismatch": ("internal_error", 500),
    "install_dir_unwritable": ("internal_error", 500),
    "insecure_mirror": ("invalid_spec", 400),
    "invalid_mirror": ("invalid_spec", 400),
    "invalid_target": ("internal_error", 500),
    "zip_slip": ("internal_error", 500),
    "unsafe_entry": ("internal_error", 500),
    "limit_exceeded": ("internal_error", 500),
    "unsafe_target": ("internal_error", 500),
    "target_exists": ("internal_error", 500),
    "cancelled": ("internal_error", 500),
}

#: 全部已登记 reason（供 contract 测试与文档枚举）。
REASONS: tuple[str, ...] = tuple(ERROR_CODES)


def error_code_for(reason: str) -> str:
    """reason → 既有 err_code（未登记兜底 `internal_error`）。"""
    return ERROR_CODES.get(reason, (DEFAULT_ERROR_CODE, DEFAULT_HTTP_STATUS))[0]


def http_status_for(reason: str) -> int:
    """reason → HTTP 状态（未登记兜底 500）。"""
    return ERROR_CODES.get(reason, (DEFAULT_ERROR_CODE, DEFAULT_HTTP_STATUS))[1]


def reason_details(reason: str, **extra: object) -> dict[str, object]:
    """组装 API 信封里的 `details`：至少含 `reason`，其余按需附加。"""
    details: dict[str, object] = {"reason": reason}
    details.update({key: value for key, value in extra.items() if value is not None})
    return details


class ProvisionError(RuntimeError):
    """供给层错误的基类：`reason` 机读、`detail` 人读、`code/status` 来自映射表。"""

    reason: str = "internal_error"

    def __init__(
        self,
        reason: str,
        detail: str = "",
        *,
        engine: str = "",
        version: str = "",
        extra: Mapping[str, object] | None = None,
    ) -> None:
        self.reason = reason
        self.detail = detail
        self.engine = engine
        self.version = version
        self.extra: dict[str, object] = dict(extra or {})
        super().__init__(f"{reason}：{detail}" if detail else reason)

    @property
    def err_code(self) -> str:
        return error_code_for(self.reason)

    @property
    def http_status(self) -> int:
        return http_status_for(self.reason)

    def to_details(self) -> dict[str, object]:
        return reason_details(
            self.reason,
            engine=self.engine or None,
            version=self.version or None,
            **self.extra,
        )


class DownloadError(ProvisionError):
    """网络下载失败（5xx 重试耗尽 / 4xx / 传输中断 / 大小不符）。"""

    reason = "download_failed"

    def __init__(self, detail: str = "", *, reason: str = "download_failed", **kwargs) -> None:
        super().__init__(reason, detail, **kwargs)


class ChecksumMismatch(ProvisionError):
    """sha256 与 lock 表/TOFU 记录不一致：产物已删除，必须重下。"""

    reason = "checksum_mismatch"

    def __init__(self, detail: str = "", **kwargs) -> None:
        super().__init__("checksum_mismatch", detail, **kwargs)


class DiskFull(ProvisionError):
    """磁盘余量不足（§5.5：下载大小 × 1.6 + 200MB）。"""

    reason = "disk_full"

    def __init__(self, detail: str = "", **kwargs) -> None:
        super().__init__("disk_full", detail, **kwargs)


class OfflineArtifactMissing(ProvisionError):
    """离线目录里没有 lock 表期望的 zip（§5.4）。"""

    reason = "offline_artifact_missing"

    def __init__(self, detail: str = "", **kwargs) -> None:
        super().__init__("offline_artifact_missing", detail, **kwargs)


class UnsupportedPlatform(ProvisionError):
    """当前 platform×arch 不在 lock 表里（T4 的 precheck 第一道）。"""

    reason = "unsupported_platform"

    def __init__(self, detail: str = "", **kwargs) -> None:
        super().__init__("unsupported_platform", detail, **kwargs)


class InstallInProgress(ProvisionError):
    """`.install.lock` 被别人持有（§5.5 → queue_full 429）。"""

    reason = "install_in_progress"

    def __init__(self, detail: str = "", **kwargs) -> None:
        super().__init__("install_in_progress", detail, **kwargs)


class ExtractError(ProvisionError):
    """解压失败/拒绝（zip-slip、符号链接、超限、目标不合法）。"""

    reason = "extract_failed"

    def __init__(self, detail: str = "", *, reason: str = "extract_failed", **kwargs) -> None:
        super().__init__(reason, detail, **kwargs)


class InvalidArtifact(ProvisionError):
    """产物结构不对（缺主可执行文件、目录为空）。"""

    reason = "invalid_artifact"

    def __init__(self, detail: str = "", **kwargs) -> None:
        super().__init__("invalid_artifact", detail, **kwargs)


class ProbeFailed(ProvisionError):
    """真启动探针失败（§5.2：登记 status=broken，文件保留）。"""

    reason = "probe_failed"

    def __init__(self, detail: str = "", **kwargs) -> None:
        super().__init__("probe_failed", detail, **kwargs)


class LeaseHeld(ProvisionError):
    """版本仍有租约，拒绝删除（§3.6）。"""

    reason = "lease_held"

    def __init__(self, detail: str = "", **kwargs) -> None:
        super().__init__("lease_held", detail, **kwargs)


class VersionNotInstalled(ProvisionError):
    """目标版本不在 manifest 里。"""

    reason = "version_not_installed"

    def __init__(self, detail: str = "", **kwargs) -> None:
        super().__init__("version_not_installed", detail, **kwargs)


class BrowserNotInstalled(ProvisionError):
    """引擎没有任何可用安装。"""

    reason = "browser_not_installed"

    def __init__(self, detail: str = "", **kwargs) -> None:
        super().__init__("browser_not_installed", detail, **kwargs)
