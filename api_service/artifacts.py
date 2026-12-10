"""产物登记、查询、下载路径校验与 TTL 清理（计划书 4.5 / 5.2 / 7.4 节）。

产物（artifact）指任务运行产生的截图、日志、报告等文件。本模块只做纯逻辑，
HTTP 接线在 api_service/routers/tasks.py：

- **登记**：register_artifact 只接受位于 <data_dir>/runs/ 之下的普通文件，
  入库字段含 sha256、size_bytes、content_type、kind 与相对 runs/ 的 POSIX 路径
  （不含绝对路径，避免把本机目录写进库/响应）；
- **查询**：get_artifact / list_artifacts（按任务或 kind 过滤）；
- **下载**：resolve_artifact_file 先 Path.resolve() 再校验结果仍在 runs/ 之下，
  因此 ../ 路径穿越与符号链接逃逸都会被拒绝（7.4 节）；
- **TTL**：cleanup_expired_artifacts 删除超过 KUNKUN_API_ARTIFACT_TTL_DAYS
  （默认 7 天）的产物行与文件；0 表示关闭清理。

错误约定：ArtifactPathError（路径非法/越界，路由层映射 400）、
ArtifactNotFoundError（行或文件不存在，路由层映射 404）。两者都不携带
绝对路径文本，避免错误信息泄漏本机目录。
"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final
from uuid import uuid4

from loguru import logger

from api_service import storage
from api_service.config import RUNS_DIR_NAME
from api_service.models import now_rfc3339

__all__ = [
    "ARTIFACT_ID_PREFIX",
    "ARTIFACT_TTL_ENV",
    "ArtifactError",
    "ArtifactNotFoundError",
    "ArtifactPathError",
    "ArtifactRecord",
    "cleanup_expired_artifacts",
    "delete_artifact",
    "get_artifact",
    "guess_content_type",
    "list_artifacts",
    "register_artifact",
    "resolve_artifact_file",
    "resolve_artifact_ttl_days",
    "runs_dir_for",
]

#: 产物 ID 前缀（6.3 节"稳定 ID"：art_ + 12 位随机 hex，永不复用）
ARTIFACT_ID_PREFIX: Final[str] = "art_"
#: 产物 TTL 环境变量与默认天数（4.5 节保留策略）
ARTIFACT_TTL_ENV: Final[str] = "KUNKUN_API_ARTIFACT_TTL_DAYS"
DEFAULT_ARTIFACT_TTL_DAYS: Final[int] = 7
#: 无法从扩展名推断时的兜底 content-type
DEFAULT_CONTENT_TYPE: Final[str] = "application/octet-stream"
#: 计算 sha256 时的分块大小（1MB，避免大文件整块读入内存）
_HASH_CHUNK_BYTES: Final[int] = 1024 * 1024


class ArtifactError(ValueError):
    """产物相关业务异常基类（路由层按具体类型映射 HTTP 状态）。"""


class ArtifactPathError(ArtifactError):
    """产物路径非法：绝对路径、路径穿越或符号链接逃逸（7.4 节，映射 400）。"""


class ArtifactNotFoundError(ArtifactError):
    """产物行或磁盘文件不存在（映射 404）。"""


@dataclass(frozen=True, slots=True)
class ArtifactRecord:
    """artifacts 表一行对应的只读视图（路由层/测试复用）。"""

    artifact_id: str
    task_id: str | None
    kind: str
    rel_path: str
    sha256: str | None
    size_bytes: int | None
    content_type: str | None
    created_at: str

    @property
    def file_name(self) -> str:
        """产物文件名（只有文件名，不含目录，用于下载头）。"""
        return Path(self.rel_path or "").name or self.artifact_id

    def to_dict(self) -> dict[str, Any]:
        """返回可 JSON 化的元信息（不含任何绝对路径）。"""
        return {
            "artifact_id": self.artifact_id,
            "task_id": self.task_id,
            "kind": self.kind,
            "file_name": self.file_name,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "content_type": self.content_type,
            "created_at": self.created_at,
        }


def runs_dir_for(db_path: str | Path | None = None) -> Path:
    """返回产物根目录 <data_dir>/runs（与 APISettings.runs_dir 同口径）。"""
    resolved_db = storage.get_db_path(db_path)
    return Path(resolved_db).expanduser().resolve().parent / RUNS_DIR_NAME


def resolve_artifact_ttl_days(env: Mapping[str, str] | None = None) -> int:
    """读取产物保留天数：环境变量优先，非法值告警并回退默认 7 天。

    返回 0 表示关闭 TTL 清理（保留所有产物）。
    """
    source = os.environ if env is None else env
    raw = source.get(ARTIFACT_TTL_ENV)
    if raw is None or not str(raw).strip():
        return DEFAULT_ARTIFACT_TTL_DAYS
    try:
        value = int(str(raw).strip())
    except ValueError:
        logger.warning(
            "{} 不是整数，已回退默认 {} 天: {}",
            ARTIFACT_TTL_ENV,
            DEFAULT_ARTIFACT_TTL_DAYS,
            raw,
        )
        return DEFAULT_ARTIFACT_TTL_DAYS
    return max(0, value)


def guess_content_type(path: str | Path) -> str:
    """按扩展名猜测 content-type（推断失败用 application/octet-stream）。"""
    guessed, _encoding = mimetypes.guess_type(str(path))
    return guessed or DEFAULT_CONTENT_TYPE


def _hash_file(path: Path) -> tuple[str, int]:
    """分块计算文件的 sha256 与字节数。"""
    digest = hashlib.sha256()
    size_bytes = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
            size_bytes += len(chunk)
    return digest.hexdigest(), size_bytes


def _relative_to_runs(path: Path, runs_root: Path) -> str:
    """把文件路径规范化为相对 runs/ 的 POSIX 路径；越界抛 ArtifactPathError。"""
    resolved_root = runs_root.resolve()
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise ArtifactPathError("产物文件无法解析或不存在") from exc
    if resolved != resolved_root and resolved_root not in resolved.parents:
        raise ArtifactPathError("产物路径越界：必须位于 <data_dir>/runs/ 之下")
    return resolved.relative_to(resolved_root).as_posix()


def _row_to_artifact(row: sqlite3.Row | None) -> ArtifactRecord | None:
    """sqlite3.Row → ArtifactRecord（None 原样返回）。"""
    if row is None:
        return None
    return ArtifactRecord(
        artifact_id=str(row["artifact_id"]),
        task_id=None if row["task_id"] is None else str(row["task_id"]),
        kind=str(row["kind"]),
        rel_path=str(row["rel_path"]),
        sha256=None if row["sha256"] is None else str(row["sha256"]),
        size_bytes=None if row["size_bytes"] is None else int(row["size_bytes"]),
        content_type=None if row["content_type"] is None else str(row["content_type"]),
        created_at=str(row["created_at"]),
    )


def register_artifact(
    task_id: str | None,
    path: str | Path,
    *,
    kind: str = "file",
    db_path: str | Path | None = None,
    content_type: str | None = None,
    artifact_id: str | None = None,
) -> ArtifactRecord:
    """登记一个产物文件（计算 sha256/尺寸/类型）并返回记录。

    参数：
        task_id：所属任务 ID（可为 None，例如服务级日志）。
        path：产物文件路径，解析后必须位于 <data_dir>/runs/ 之下。
        kind：产物类型（screenshot / report / log / file 等，自由文本）。
        db_path：数据库路径（缺省用模块级默认，测试可注水 tmp）。
        content_type：显式 content-type；None 时按扩展名推断。
        artifact_id：显式产物 ID（测试/重放用）；None 时生成 art_ + 12 hex。

    抛出：
        ArtifactPathError：文件不存在或路径越界。
    """
    resolved_db = storage.get_db_path(db_path)
    runs_root = runs_dir_for(resolved_db)
    source = Path(path).expanduser()
    if not source.is_file():
        raise ArtifactPathError("产物文件不存在或不是普通文件")
    rel_path = _relative_to_runs(source, runs_root)
    resolved_source = source.resolve()
    sha256_value, size_bytes = _hash_file(resolved_source)
    created_at = now_rfc3339()
    record = ArtifactRecord(
        artifact_id=artifact_id or f"{ARTIFACT_ID_PREFIX}{uuid4().hex[:12]}",
        task_id=task_id,
        kind=str(kind or "file"),
        rel_path=rel_path,
        sha256=sha256_value,
        size_bytes=size_bytes,
        content_type=content_type or guess_content_type(resolved_source),
        created_at=created_at,
    )
    conn = storage.get_connection(resolved_db)
    with storage.transaction(conn, immediate=True):
        conn.execute(
            """
            INSERT OR REPLACE INTO artifacts(
                artifact_id, task_id, kind, rel_path, sha256, size_bytes,
                content_type, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.artifact_id,
                record.task_id,
                record.kind,
                record.rel_path,
                record.sha256,
                record.size_bytes,
                record.content_type,
                record.created_at,
            ),
        )
    logger.info(
        "产物已登记: artifact_id={} task_id={} kind={} size_bytes={}",
        record.artifact_id,
        record.task_id,
        record.kind,
        record.size_bytes,
    )
    return record


def get_artifact(
    artifact_id: str, db_path: str | Path | None = None
) -> ArtifactRecord | None:
    """按 artifact_id 查询产物记录；不存在返回 None。"""
    conn = storage.get_connection(db_path)
    row = conn.execute(
        "SELECT * FROM artifacts WHERE artifact_id = ?", (str(artifact_id),)
    ).fetchone()
    return _row_to_artifact(row)


def list_artifacts(
    task_id: str,
    *,
    kind: str | None = None,
    db_path: str | Path | None = None,
) -> list[ArtifactRecord]:
    """列出某个任务的产物（可按 kind 过滤），按登记时间升序。"""
    sql = "SELECT * FROM artifacts WHERE task_id = ?"
    params: list[Any] = [str(task_id)]
    if kind:
        sql += " AND kind = ?"
        params.append(str(kind))
    sql += " ORDER BY created_at, artifact_id"
    conn = storage.get_connection(db_path)
    records: list[ArtifactRecord] = []
    for row in conn.execute(sql, tuple(params)):
        record = _row_to_artifact(row)
        if record is not None:
            records.append(record)
    return records


def resolve_artifact_file(
    artifact: ArtifactRecord, db_path: str | Path | None = None
) -> Path:
    """把产物记录解析成可下载的磁盘路径，并做路径穿越/符号链接校验。

    抛出：
        ArtifactPathError：rel_path 为绝对路径、解析后越界或无法解析。
        ArtifactNotFoundError：文件不在磁盘上（已被清理/删除）。
    """
    resolved_db = storage.get_db_path(db_path)
    runs_root = runs_dir_for(resolved_db)
    raw = str(artifact.rel_path or "").strip()
    if not raw:
        raise ArtifactPathError("产物记录缺少相对路径")
    candidate = Path(raw)
    if candidate.is_absolute():
        raise ArtifactPathError("产物路径必须是相对 runs/ 的路径")
    resolved_root = runs_root.resolve()
    try:
        resolved = (runs_root / candidate).resolve(strict=False)
    except OSError as exc:
        raise ArtifactPathError("产物路径无法解析") from exc
    if resolved != resolved_root and resolved_root not in resolved.parents:
        raise ArtifactPathError("产物路径越界（路径穿越或符号链接逃逸），已拒绝下载")
    if not resolved.is_file():
        raise ArtifactNotFoundError("产物文件不存在或已过期")
    return resolved


def _remove_file_quietly(artifact: ArtifactRecord, db_path: str | Path | None) -> None:
    """尽力删除产物文件（路径越界或已不存在时只记日志，不影响清理主流程）。"""
    try:
        path = resolve_artifact_file(artifact, db_path)
    except ArtifactNotFoundError:
        return
    except ArtifactPathError as exc:
        logger.warning(
            "清理产物时跳过越界路径: artifact_id={} error={}", artifact.artifact_id, exc
        )
        return
    try:
        path.unlink()
    except OSError as exc:  # pragma: no cover - 文件系统异常
        logger.warning(
            "删除产物文件失败: artifact_id={} error={}", artifact.artifact_id, exc
        )


def delete_artifact(
    artifact_id: str,
    *,
    db_path: str | Path | None = None,
    remove_file: bool = True,
) -> bool:
    """删除一条产物记录（可选同时删文件）；返回是否命中一行。"""
    record = get_artifact(artifact_id, db_path)
    if record is None:
        return False
    if remove_file:
        _remove_file_quietly(record, db_path)
    conn = storage.get_connection(db_path)
    with storage.transaction(conn, immediate=True):
        cursor = conn.execute(
            "DELETE FROM artifacts WHERE artifact_id = ?", (record.artifact_id,)
        )
    logger.info("产物已删除: artifact_id={}", record.artifact_id)
    return cursor.rowcount == 1


def cleanup_expired_artifacts(
    *,
    db_path: str | Path | None = None,
    ttl_days: int | None = None,
    now: datetime | None = None,
    remove_files: bool = True,
) -> list[str]:
    """清理超过保留期的产物（行 + 文件），返回被删除的 artifact_id 列表。

    参数：
        db_path：数据库路径（缺省用模块级默认）。
        ttl_days：保留天数；None 时读环境变量（默认 7 天）；0 表示不清理。
        now：参考时间（测试可注入固定时间）。
        remove_files：是否同时删除磁盘文件（False 只清行，用于排查）。

    说明：只清理 created_at 早于截止时间的行；文件已丢失或路径越界时仍会删行
    （避免僵尸记录），但不会删除 runs/ 之外的任何文件。
    """
    resolved_ttl = (
        resolve_artifact_ttl_days() if ttl_days is None else max(0, int(ttl_days))
    )
    if resolved_ttl <= 0:
        logger.debug("产物 TTL 清理已关闭（ttl_days=0）")
        return []
    reference = now or datetime.now().astimezone()
    cutoff = (reference - timedelta(days=resolved_ttl)).isoformat(timespec="seconds")
    conn = storage.get_connection(db_path)
    rows = conn.execute(
        "SELECT * FROM artifacts WHERE created_at < ? ORDER BY created_at",
        (cutoff,),
    ).fetchall()
    removed: list[str] = []
    for row in rows:
        record = _row_to_artifact(row)
        if record is None:  # pragma: no cover - 防御性分支
            continue
        if remove_files:
            _remove_file_quietly(record, db_path)
        with storage.transaction(conn, immediate=True):
            conn.execute(
                "DELETE FROM artifacts WHERE artifact_id = ?", (record.artifact_id,)
            )
        removed.append(record.artifact_id)
    if removed:
        logger.info(
            "已清理 {} 个过期产物（保留 {} 天，截止 {}）",
            len(removed),
            resolved_ttl,
            cutoff,
        )
    return removed
