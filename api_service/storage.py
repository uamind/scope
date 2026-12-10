"""API 服务 SQLite 存储层：建表、迁移与仓储函数（计划书 3.2 / 3.3 节）。

设计要点：

- **WAL + `busy_timeout=5000`**：单机零依赖，父进程轮询与子进程写入可并发；
- **thread-local 连接**：每个线程一条连接（`check_same_thread` 保持默认安全），
  连接不跨线程复用；测试用 `close_connections` 清理；
- **autocommit + 显式事务**：`isolation_level=None`，需要原子领取（T6）时用
  `transaction(conn, immediate=True)` 发 `BEGIN IMMEDIATE`，行为可预测；
- **schema_meta 版本表 + `_MIGRATIONS`**：后续任务（T6-T9）只追加新版本，
  不改已发布的建表语句；
- **db_path 注水**：所有函数都接受 `db_path` 参数，测试可指向 `tmp_path`；
  不传时使用模块级 `DB_PATH`（`configure_db_path` 可改写）。

表结构基线（T5 建立，字段可被后续任务用新迁移扩展）：

- `tasks`：任务主表（状态机、spec、进度、错误、时间戳）；
- `task_events`：事件流（`(task_id, seq)` 主键，供 SSE/webhook 使用）；
- `task_results`：结果最小集（每次访问一行）；
- `artifacts`：产物登记（相对路径 + sha256，下载前做路径校验）；
- `api_tokens`：token 元数据（只存 `sha256(salt+token)`，不存明文）；
- `audit_log`：写操作审计（含 request_id）；
- `instances` / `instance_clients` / `instance_actions`（v2，2026-11-26）：
  设备实例状态机、CDP 客户端登记与动作时间线；三表只增不删，实例票据只存 hash；
- `browser_installs`（v3，2026-11-26 浏览器供给 T9）：应用内安装浏览器内核的任务行
  （独立于 `tasks`：状态机是「预检→下载→校验→解压→登记→探针」，不是扫码任务；
  `details.reason` 用 `browser_provision.errors` 的细分词表，错误码仍是既有 21 个）。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final
from uuid import uuid4

from loguru import logger

from api_service.models import now_rfc3339

#: 当前 schema 版本；每次改表结构必须 +1 并追加 `_MIGRATIONS` 条目
SCHEMA_VERSION: Final[int] = 3
#: schema_meta 中记录版本号的键
SCHEMA_VERSION_KEY: Final[str] = "schema_version"
#: 健康检查写入的键名（证明 DB 可写）
HEALTHCHECK_KEY: Final[str] = "healthcheck_at"

#: 表清单（测试与诊断使用）
TABLES: Final[tuple[str, ...]] = (
    "schema_meta",
    "tasks",
    "task_events",
    "task_results",
    "artifacts",
    "api_tokens",
    "audit_log",
    "instances",
    "instance_clients",
    "instance_actions",
    "browser_installs",
)

_SCHEMA_META_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
""".strip()

#: 版本号 -> 该版本需要执行的 SQL 语句（顺序执行，幂等语句加 IF NOT EXISTS）
_MIGRATIONS: Final[dict[int, tuple[str, ...]]] = {
    1: (
        """
        CREATE TABLE IF NOT EXISTS tasks (
            task_id          TEXT PRIMARY KEY,
            status           TEXT NOT NULL,
            phase            TEXT,
            tag              TEXT,
            spec_json        TEXT NOT NULL,
            spec_digest      TEXT NOT NULL,
            dry_run          INTEGER NOT NULL DEFAULT 0,
            plan_json        TEXT,
            progress_json    TEXT,
            summary_json     TEXT,
            error_code       TEXT,
            error_message    TEXT,
            cancel_requested INTEGER NOT NULL DEFAULT 0,
            pid              INTEGER,
            exit_code        INTEGER,
            token_id         TEXT,
            client_ip        TEXT,
            request_id       TEXT,
            created_at       TEXT NOT NULL,
            updated_at       TEXT NOT NULL,
            started_at       TEXT,
            finished_at      TEXT,
            expires_at       TEXT
        )
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_tasks_created_at ON tasks(created_at)
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_tasks_tag ON tasks(tag)
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_tasks_spec_digest ON tasks(spec_digest)
        """.strip(),
        """
        CREATE TABLE IF NOT EXISTS task_events (
            task_id     TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
            seq         INTEGER NOT NULL,
            at          TEXT NOT NULL,
            type        TEXT NOT NULL,
            phase       TEXT,
            visit_index INTEGER,
            payload_json TEXT,
            PRIMARY KEY (task_id, seq)
        )
        """.strip(),
        """
        CREATE TABLE IF NOT EXISTS task_results (
            task_id        TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
            visit_index    INTEGER NOT NULL,
            url            TEXT,
            status         TEXT,
            outbound_ip    TEXT,
            user_agent     TEXT,
            dwell_seconds  REAL,
            clicked        INTEGER,
            captcha_solved INTEGER,
            trace_path     TEXT,
            payload_json   TEXT,
            created_at     TEXT NOT NULL,
            PRIMARY KEY (task_id, visit_index)
        )
        """.strip(),
        """
        CREATE TABLE IF NOT EXISTS artifacts (
            artifact_id  TEXT PRIMARY KEY,
            task_id      TEXT REFERENCES tasks(task_id) ON DELETE CASCADE,
            kind         TEXT NOT NULL,
            rel_path     TEXT NOT NULL,
            sha256       TEXT,
            size_bytes   INTEGER,
            content_type TEXT,
            created_at   TEXT NOT NULL
        )
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_artifacts_task_id ON artifacts(task_id)
        """.strip(),
        """
        CREATE TABLE IF NOT EXISTS api_tokens (
            token_id     TEXT PRIMARY KEY,
            name         TEXT NOT NULL,
            token_prefix TEXT NOT NULL UNIQUE,
            token_hash   TEXT NOT NULL,
            salt         TEXT NOT NULL,
            scopes       TEXT NOT NULL,
            created_at   TEXT NOT NULL,
            revoked_at   TEXT,
            last_used_at TEXT,
            last_used_ip TEXT
        )
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_api_tokens_prefix ON api_tokens(token_prefix)
        """.strip(),
        """
        CREATE TABLE IF NOT EXISTS audit_log (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            at          TEXT NOT NULL,
            token_id    TEXT,
            ip          TEXT,
            method      TEXT,
            path        TEXT,
            status      INTEGER,
            request_id  TEXT,
            spec_digest TEXT,
            detail      TEXT
        )
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_audit_log_at ON audit_log(at)
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_audit_log_request_id ON audit_log(request_id)
        """.strip(),
    ),
    # v2（2026-11-26 设备实例 / CDP）：只增不删，三张新表 + 索引；
    # 既有 7 张表与索引一律不动（任务链路 schema 保持原样）。
    2: (
        """
        CREATE TABLE IF NOT EXISTS instances (
            instance_id       TEXT PRIMARY KEY,
            status            TEXT NOT NULL,
            mode              TEXT NOT NULL,
            device_id         TEXT,
            device_digest     TEXT,
            engine            TEXT NOT NULL,
            driver            TEXT NOT NULL,
            headless          INTEGER NOT NULL,
            profile_mode      TEXT NOT NULL,
            profile_key       TEXT,
            proxy_digest      TEXT,
            overlay_mode      TEXT NOT NULL,
            ticket_hash       TEXT NOT NULL,
            ticket_expires_at TEXT NOT NULL,
            owner_token_id    TEXT,
            pid               INTEGER,
            cdp_mode          TEXT NOT NULL,
            created_at        TEXT NOT NULL,
            ready_at          TEXT,
            last_active_at    TEXT NOT NULL,
            expires_at        TEXT NOT NULL,
            closed_at         TEXT,
            failure_json      TEXT,
            tags_json         TEXT,
            close_reason      TEXT,
            client_ip         TEXT,
            request_id        TEXT
        )
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_instances_status ON instances(status)
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_instances_created_at ON instances(created_at)
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_instances_device_id ON instances(device_id)
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_instances_owner_token ON instances(owner_token_id)
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_instances_mode ON instances(mode)
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_instances_status_expires
            ON instances(status, expires_at)
        """.strip(),
        """
        CREATE TABLE IF NOT EXISTS instance_clients (
            instance_id     TEXT NOT NULL,
            client_id       TEXT NOT NULL,
            role            TEXT NOT NULL,
            connected_at    TEXT NOT NULL,
            disconnected_at TEXT,
            remote_addr     TEXT,
            user_agent      TEXT,
            last_seen_at    TEXT,
            PRIMARY KEY (instance_id, client_id)
        )
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_instance_clients_instance
            ON instance_clients(instance_id, connected_at)
        """.strip(),
        """
        CREATE TABLE IF NOT EXISTS instance_actions (
            instance_id TEXT NOT NULL,
            seq         INTEGER NOT NULL,
            at          TEXT NOT NULL,
            source      TEXT NOT NULL,
            kind        TEXT NOT NULL,
            x           REAL,
            y           REAL,
            label       TEXT,
            target_id   TEXT,
            method      TEXT,
            digest      TEXT,
            PRIMARY KEY (instance_id, seq)
        )
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_instance_actions_instance_at
            ON instance_actions(instance_id, at)
        """.strip(),
    ),
    # v3（2026-11-26 浏览器供给 / T9）：浏览器安装任务独立落库。
    # 不复用 tasks 表（计划书 §7.1：避免污染任务列表与结果最小集字段）；
    # 只追加一张表与三个索引，既有 10 张表一律不动。
    3: (
        """
        CREATE TABLE IF NOT EXISTS browser_installs (
            job_id      TEXT PRIMARY KEY,
            engine      TEXT NOT NULL,
            source      TEXT NOT NULL,
            version     TEXT,
            mirror      TEXT,
            offline_dir TEXT,
            state       TEXT NOT NULL,
            progress    REAL NOT NULL DEFAULT 0,
            bytes_done  INTEGER NOT NULL DEFAULT 0,
            bytes_total INTEGER,
            message     TEXT,
            reason      TEXT,
            err_code    TEXT,
            path        TEXT,
            pid         INTEGER,
            exit_code   INTEGER,
            token_id    TEXT,
            client_ip   TEXT,
            request_id  TEXT,
            created_at  TEXT NOT NULL,
            updated_at  TEXT NOT NULL,
            started_at  TEXT,
            finished_at TEXT
        )
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_browser_installs_state
            ON browser_installs(state)
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_browser_installs_created_at
            ON browser_installs(created_at)
        """.strip(),
        """
        CREATE INDEX IF NOT EXISTS idx_browser_installs_engine
            ON browser_installs(engine, created_at)
        """.strip(),
    ),
}


def _default_db_path() -> Path:
    """默认数据库路径（由 `APISettings.data_dir` 派生，禁止 Path(__file__)）。"""
    from api_service.config import get_settings

    return get_settings().db_path


#: 模块级默认数据库路径；`configure_db_path` 可改写（测试/打包运行目录）
DB_PATH: Path = _default_db_path()

_CONN_LOCAL = threading.local()


def configure_db_path(db_path: str | Path | None) -> Path:
    """改写模块级默认数据库路径，并关闭已有连接（避免读到旧库）。"""
    global DB_PATH
    close_connections()
    DB_PATH = Path(db_path).expanduser() if db_path is not None else _default_db_path()
    return DB_PATH


def get_db_path(db_path: str | Path | None = None) -> Path:
    """解析实际使用的数据库路径：显式入参 > 模块级 DB_PATH。"""
    return Path(db_path).expanduser() if db_path is not None else Path(DB_PATH)


def _thread_connections() -> dict[str, sqlite3.Connection]:
    connections = getattr(_CONN_LOCAL, "connections", None)
    if connections is None:
        connections = {}
        _CONN_LOCAL.connections = connections
    return connections


def get_connection(db_path: str | Path | None = None) -> sqlite3.Connection:
    """返回当前线程的连接（按数据库路径缓存，首次打开时设置 PRAGMA）。"""
    path = get_db_path(db_path)
    connections = _thread_connections()
    key = str(path)
    conn = connections.get(key)
    if conn is not None:
        return conn

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    connections[key] = conn
    logger.debug("已建立 SQLite 连接: {}", path)
    return conn


def close_connections(db_path: str | Path | None = None) -> None:
    """关闭当前线程的 SQLite 连接（传 `db_path` 时只关这一条）。"""
    connections = _thread_connections()
    if db_path is None:
        targets = list(connections)
    else:
        targets = [str(get_db_path(db_path))]
    for key in targets:
        conn = connections.pop(key, None)
        if conn is None:
            continue
        try:
            conn.close()
        except sqlite3.Error:  # pragma: no cover - 关闭失败不影响后续
            logger.warning("关闭 SQLite 连接失败: {}", key)


@contextmanager
def transaction(
    conn: sqlite3.Connection, *, immediate: bool = False
) -> Iterator[sqlite3.Connection]:
    """显式事务：`immediate=True` 用 BEGIN IMMEDIATE 做写锁抢占（T6 原子领取用）。"""
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _execute(conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
    return conn.execute(sql, tuple(params))


def get_meta(key: str, db_path: str | Path | None = None, *, default: str | None = None) -> str | None:
    """读取 schema_meta 中的值；表不存在时返回 default。"""
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT value FROM schema_meta WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        return default
    return None if row is None else str(row["value"])


def set_meta(key: str, value: str, db_path: str | Path | None = None) -> None:
    """写入 schema_meta（不存在则插入）。"""
    conn = get_connection(db_path)
    with transaction(conn, immediate=True):
        _execute(
            conn,
            """
            INSERT INTO schema_meta(key, value, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, value, now_rfc3339()),
        )


def get_schema_version(db_path: str | Path | None = None) -> int:
    """读取当前 schema 版本；未初始化返回 0。"""
    value = get_meta(SCHEMA_VERSION_KEY, db_path)
    if value is None:
        return 0
    try:
        return int(value)
    except ValueError:  # pragma: no cover - 版本值被手工改坏
        logger.warning("schema_meta 版本值非法: {}", value)
        return 0


def init_db(db_path: str | Path | None = None) -> Path:
    """初始化/升级数据库到 `SCHEMA_VERSION`，返回数据库路径（幂等）。"""
    path = get_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = get_connection(path)
    _execute(conn, _SCHEMA_META_DDL)

    current = get_schema_version(path)
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            f"数据库 schema 版本 {current} 高于服务支持的 {SCHEMA_VERSION}，请升级程序"
        )
    if current == SCHEMA_VERSION:
        return path

    applied: list[int] = []
    for version in range(current + 1, SCHEMA_VERSION + 1):
        statements = _MIGRATIONS.get(version)
        if statements is None:
            raise RuntimeError(f"缺少 schema 版本 {version} 的迁移脚本")
        with transaction(conn, immediate=True):
            for statement in statements:
                _execute(conn, statement)
            _execute(
                conn,
                """
                INSERT INTO schema_meta(key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (SCHEMA_VERSION_KEY, str(version), now_rfc3339()),
            )
        applied.append(version)

    if applied:
        logger.info("SQLite schema 已迁移到 v{}: {}", SCHEMA_VERSION, path)
    return path


def ping(db_path: str | Path | None = None) -> tuple[bool, str | None]:
    """健康检查：写一条 schema_meta 记录，证明数据库可连接且可写（7.5 节）。"""
    try:
        conn = get_connection(db_path)
        with transaction(conn, immediate=True):
            _execute(
                conn,
                """
                INSERT INTO schema_meta(key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (HEALTHCHECK_KEY, now_rfc3339(), now_rfc3339()),
            )
        return True, None
    except sqlite3.Error as exc:
        logger.warning("数据库健康检查失败: {}", exc)
        return False, type(exc).__name__


def _count(sql: str, params: Sequence[Any], db_path: str | Path | None = None) -> int:
    conn = get_connection(db_path)
    row = conn.execute(sql, tuple(params)).fetchone()
    return 0 if row is None else int(row[0])


def count_tasks_by_status(statuses: Sequence[str], db_path: str | Path | None = None) -> int:
    """统计指定状态的任务数；表不存在时返回 0（服务尚未初始化）。"""
    if not statuses:
        return 0
    placeholders = ",".join("?" for _ in statuses)
    try:
        return _count(
            f"SELECT COUNT(*) FROM tasks WHERE status IN ({placeholders})",
            list(statuses),
            db_path,
        )
    except sqlite3.Error:
        return 0


def queue_depth(db_path: str | Path | None = None) -> int:
    """队列深度：排队 + 准备中 + 运行中的任务数（`/healthz.queue_depth`）。"""
    from libs.kunkun_engine.spec import ACTIVE_TASK_STATES

    return count_tasks_by_status([state.value for state in ACTIVE_TASK_STATES], db_path)


def running_task_count(db_path: str | Path | None = None) -> int:
    """运行中的任务数（不含排队）。"""
    from libs.kunkun_engine.spec import TaskState

    return count_tasks_by_status([TaskState.RUNNING.value], db_path)


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    """sqlite3.Row 转 dict（None 原样返回）。"""
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


# --------------------------------------------------------------------------- #
# api_tokens 仓储：只存 sha256(salt+token)，明文永不落库（计划书 7.1 节）
# --------------------------------------------------------------------------- #


def create_api_token(
    *,
    name: str,
    token_hash: str,
    salt: str,
    token_prefix: str,
    scopes: Sequence[str],
    token_id: str | None = None,
    created_at: str | None = None,
    db_path: str | Path | None = None,
) -> str:
    """登记一个 token 元数据，返回 token_id（明文由调用方持有，不落库）。"""
    resolved_id = token_id or f"tok_{uuid4().hex[:12]}"
    conn = get_connection(db_path)
    with transaction(conn, immediate=True):
        _execute(
            conn,
            """
            INSERT INTO api_tokens(token_id, name, token_prefix, token_hash, salt, scopes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                resolved_id,
                name,
                token_prefix,
                token_hash,
                salt,
                " ".join(scopes),
                created_at or now_rfc3339(),
            ),
        )
    return resolved_id


def find_token_by_prefix(
    token_prefix: str, db_path: str | Path | None = None
) -> sqlite3.Row | None:
    """按 token 前缀查库（唯一索引，用于鉴权时定位候选行）。"""
    conn = get_connection(db_path)
    return conn.execute(
        "SELECT * FROM api_tokens WHERE token_prefix = ?", (token_prefix,)
    ).fetchone()


def get_token(token_id: str, db_path: str | Path | None = None) -> sqlite3.Row | None:
    """按 token_id 查库。"""
    conn = get_connection(db_path)
    return conn.execute("SELECT * FROM api_tokens WHERE token_id = ?", (token_id,)).fetchone()


def count_tokens(db_path: str | Path | None = None) -> int:
    """token 总数（含已吊销）；首次启动引导用它判断是否已初始化。"""
    try:
        return _count("SELECT COUNT(*) FROM api_tokens", (), db_path)
    except sqlite3.Error:
        return 0


def touch_token(
    token_id: str,
    *,
    ip: str | None = None,
    at: str | None = None,
    db_path: str | Path | None = None,
) -> None:
    """记录 token 最近使用时间与来源 IP（计划书 7.1 节"便于排查泄露"）。"""
    conn = get_connection(db_path)
    with transaction(conn, immediate=True):
        _execute(
            conn,
            "UPDATE api_tokens SET last_used_at = ?, last_used_ip = ? WHERE token_id = ?",
            (at or now_rfc3339(), ip, token_id),
        )


def revoke_token(
    token_id: str, *, at: str | None = None, db_path: str | Path | None = None
) -> None:
    """吊销 token（已吊销的 token 立刻失效，计划书 7.1 节）。"""
    conn = get_connection(db_path)
    with transaction(conn, immediate=True):
        _execute(
            conn,
            "UPDATE api_tokens SET revoked_at = ? WHERE token_id = ? AND revoked_at IS NULL",
            (at or now_rfc3339(), token_id),
        )


def list_tokens(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """列出全部 token 元数据（不含 hash/salt，供诊断使用）。"""
    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT token_id, name, token_prefix, scopes, created_at, revoked_at,"
        " last_used_at, last_used_ip FROM api_tokens ORDER BY created_at"
    ).fetchall()
    return [dict(row) for row in rows]


# --------------------------------------------------------------------------- #
# audit_log：写操作审计（T11 会补 JSONL 双写与字段扩展）
# --------------------------------------------------------------------------- #


def record_audit(
    *,
    method: str,
    path: str,
    status: int,
    request_id: str | None = None,
    token_id: str | None = None,
    ip: str | None = None,
    spec_digest: str | None = None,
    detail: Mapping[str, Any] | None = None,
    at: str | None = None,
    db_path: str | Path | None = None,
) -> None:
    """写入一条审计记录；失败只告警，绝不影响主请求。"""
    try:
        conn = get_connection(db_path)
        with transaction(conn, immediate=True):
            _execute(
                conn,
                """
                INSERT INTO audit_log(at, token_id, ip, method, path, status, request_id, spec_digest, detail)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    at or now_rfc3339(),
                    token_id,
                    ip,
                    method,
                    path,
                    int(status),
                    request_id,
                    spec_digest,
                    None if detail is None else json.dumps(detail, ensure_ascii=False),
                ),
            )
    except sqlite3.Error as exc:  # pragma: no cover - 审计失败不阻塞请求
        logger.warning("写入审计日志失败: {}", exc)


def list_audit_log(
    *, limit: int = 50, db_path: str | Path | None = None
) -> list[dict[str, Any]]:
    """按时间倒序列出审计记录（测试与诊断使用）。"""
    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (int(limit),)
    ).fetchall()
    return [dict(row) for row in rows]

# --------------------------------------------------------------------------- #
# instances / instance_clients / instance_actions（设备实例，schema v2）
#
# 约定（2026-11-26 实例需求 §6）：
# - 三张表只增不删：迁移只追加建表语句，既有表与索引一律不动；
# - ticket 只存 hash（`ticket_hash` 列），明文只在进程内存里短暂持有，落库/日志
#   永远拿不到可用票据；
# - `instance_actions` 保留 7 天（由实例管理器按时间清理），帧不落库。
# --------------------------------------------------------------------------- #

#: instances 表可写列（insert/update 的白名单，未知列直接忽略）
INSTANCE_COLUMNS: Final[tuple[str, ...]] = (
    "instance_id",
    "status",
    "mode",
    "device_id",
    "device_digest",
    "engine",
    "driver",
    "headless",
    "profile_mode",
    "profile_key",
    "proxy_digest",
    "overlay_mode",
    "ticket_hash",
    "ticket_expires_at",
    "owner_token_id",
    "pid",
    "cdp_mode",
    "created_at",
    "ready_at",
    "last_active_at",
    "expires_at",
    "closed_at",
    "failure_json",
    "tags_json",
    "close_reason",
    "client_ip",
    "request_id",
)

#: 实例活动态（与 `api_service.instances.manager.InstanceState` 对齐；
#: storage 不反向 import 实例包，避免依赖环）
INSTANCE_ACTIVE_STATUSES: Final[tuple[str, ...]] = ("preparing", "ready")
#: 实例终态
INSTANCE_TERMINAL_STATUSES: Final[tuple[str, ...]] = ("closed", "failed", "expired")


def _instance_row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    """instances 行转 dict；`headless` 还原成布尔值。"""
    payload = row_to_dict(row)
    if payload is None:
        return None
    payload["headless"] = bool(payload.get("headless"))
    return payload


def insert_instance(record: Mapping[str, Any], db_path: str | Path | None = None) -> None:
    """登记一条实例（列名白名单过滤；instance_id 重复会抛 IntegrityError）。"""
    columns = [name for name in INSTANCE_COLUMNS if name in record]
    if "instance_id" not in columns:
        raise ValueError("insert_instance 缺少 instance_id")
    placeholders = ",".join("?" for _ in columns)
    conn = get_connection(db_path)
    with transaction(conn, immediate=True):
        _execute(
            conn,
            f"INSERT INTO instances({','.join(columns)}) VALUES ({placeholders})",
            [record[name] for name in columns],
        )


def update_instance(
    instance_id: str,
    fields: Mapping[str, Any],
    db_path: str | Path | None = None,
) -> None:
    """按列名更新实例行（未知列忽略；没有可更新列时直接返回）。"""
    columns = [
        name for name in INSTANCE_COLUMNS if name in fields and name != "instance_id"
    ]
    if not columns:
        return
    assignments = ",".join(f"{name} = ?" for name in columns)
    conn = get_connection(db_path)
    with transaction(conn, immediate=True):
        _execute(
            conn,
            f"UPDATE instances SET {assignments} WHERE instance_id = ?",
            [fields[name] for name in columns] + [instance_id],
        )


def get_instance(
    instance_id: str, db_path: str | Path | None = None
) -> dict[str, Any] | None:
    """按 instance_id 读取实例行（不存在返回 None）。"""
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT * FROM instances WHERE instance_id = ?", (instance_id,)
    ).fetchone()
    return _instance_row_to_dict(row)


def list_instances(
    *,
    statuses: Sequence[str] | None = None,
    mode: str | None = None,
    device_id: str | None = None,
    tag: str | None = None,
    limit: int = 50,
    cursor: str | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """列表查询：status/mode/device_id/tag 过滤 + created_at 倒序 keyset 分页。"""
    clauses: list[str] = []
    params: list[Any] = []
    if statuses:
        clauses.append(f"status IN ({','.join('?' for _ in statuses)})")
        params.extend(statuses)
    if mode:
        clauses.append("mode = ?")
        params.append(mode)
    if device_id:
        clauses.append("device_id = ?")
        params.append(device_id)
    if tag:
        # tags_json 里按 `"key":"value"` 精确子串匹配，避免额外解析开销
        clauses.append("tags_json LIKE ?")
        params.append(f'%"{tag}"%')
    if cursor:
        clauses.append("created_at < ?")
        params.append(cursor)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, int(limit)))
    conn = get_connection(db_path)
    rows = conn.execute(
        f"SELECT * FROM instances{where}"
        " ORDER BY created_at DESC, instance_id DESC LIMIT ?",
        tuple(params),
    ).fetchall()
    return [item for item in (_instance_row_to_dict(row) for row in rows) if item]


def count_instances(
    *,
    statuses: Sequence[str] | None = None,
    owner_token_id: str | None = None,
    device_id: str | None = None,
    db_path: str | Path | None = None,
) -> int:
    """统计实例数（配额检查与 /healthz 使用）；表不存在时返回 0。"""
    clauses: list[str] = []
    params: list[Any] = []
    if statuses:
        clauses.append(f"status IN ({','.join('?' for _ in statuses)})")
        params.extend(statuses)
    if owner_token_id is not None:
        clauses.append("owner_token_id = ?")
        params.append(owner_token_id)
    if device_id is not None:
        clauses.append("device_id = ?")
        params.append(device_id)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    try:
        return _count(f"SELECT COUNT(*) FROM instances{where}", params, db_path)
    except sqlite3.Error:
        return 0


def close_active_instances(
    *,
    reason: str = "service_restart",
    at: str | None = None,
    db_path: str | Path | None = None,
) -> int:
    """服务重启恢复：残留活动态实例统一标为 closed（返回受影响行数）。

    需求文档 §4.1 FR-1.13：实例不持久化，重启后旧实例统一 `closed`（原因
    `service_restart`），`persist` 资料目录保留。
    """
    timestamp = at or now_rfc3339()
    placeholders = ",".join("?" for _ in INSTANCE_ACTIVE_STATUSES)
    conn = get_connection(db_path)
    with transaction(conn, immediate=True):
        cursor = _execute(
            conn,
            "UPDATE instances SET status = 'closed', closed_at = ?, close_reason = ?"
            f" WHERE status IN ({placeholders})",
            [timestamp, reason, *INSTANCE_ACTIVE_STATUSES],
        )
        return int(cursor.rowcount or 0)


def append_instance_client(
    *,
    instance_id: str,
    client_id: str,
    role: str,
    connected_at: str | None = None,
    remote_addr: str | None = None,
    user_agent: str | None = None,
    db_path: str | Path | None = None,
) -> None:
    """登记一个 CDP 客户端连接（同 (instance_id, client_id) 冲突时刷新连接信息）。"""
    timestamp = connected_at or now_rfc3339()
    conn = get_connection(db_path)
    with transaction(conn, immediate=True):
        _execute(
            conn,
            """
            INSERT INTO instance_clients(
                instance_id, client_id, role, connected_at, disconnected_at,
                remote_addr, user_agent, last_seen_at
            ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?)
            ON CONFLICT(instance_id, client_id) DO UPDATE SET
                role = excluded.role,
                connected_at = excluded.connected_at,
                disconnected_at = NULL,
                remote_addr = excluded.remote_addr,
                user_agent = excluded.user_agent,
                last_seen_at = excluded.last_seen_at
            """,
            (instance_id, client_id, role, timestamp, remote_addr, user_agent, timestamp),
        )


def close_instance_client(
    *,
    instance_id: str,
    client_id: str,
    disconnected_at: str | None = None,
    db_path: str | Path | None = None,
) -> None:
    """标记客户端已断开（只写 `disconnected_at`，行保留用于审计）。"""
    timestamp = disconnected_at or now_rfc3339()
    conn = get_connection(db_path)
    with transaction(conn, immediate=True):
        _execute(
            conn,
            "UPDATE instance_clients SET disconnected_at = ?, last_seen_at = ?"
            " WHERE instance_id = ? AND client_id = ?",
            (timestamp, timestamp, instance_id, client_id),
        )


def list_instance_clients(
    instance_id: str,
    *,
    active_only: bool = False,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """列出实例的 CDP 客户端（默认含历史连接，`active_only` 只回在线）。"""
    conn = get_connection(db_path)
    sql = "SELECT * FROM instance_clients WHERE instance_id = ?"
    if active_only:
        sql += " AND disconnected_at IS NULL"
    sql += " ORDER BY connected_at"
    return [dict(row) for row in conn.execute(sql, (instance_id,)).fetchall()]


def next_instance_seq(instance_id: str, db_path: str | Path | None = None) -> int:
    """下一个实例事件序号（按 instance_id 单调递增；单 worker 下无需加锁）。"""
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) FROM instance_actions WHERE instance_id = ?",
        (instance_id,),
    ).fetchone()
    return int(row[0] if row is not None else 0) + 1


def append_instance_action(
    *,
    instance_id: str,
    seq: int | None = None,
    at: str | None = None,
    source: str = "ai",
    kind: str,
    x: float | None = None,
    y: float | None = None,
    label: str | None = None,
    target_id: str | None = None,
    method: str | None = None,
    digest: str | None = None,
    db_path: str | Path | None = None,
) -> int:
    """追加一条实例动作，返回实际使用的 seq（label/method 由调用方先脱敏）。"""
    conn = get_connection(db_path)
    resolved_seq = int(seq) if seq is not None else next_instance_seq(instance_id, db_path)
    with transaction(conn, immediate=True):
        _execute(
            conn,
            """
            INSERT INTO instance_actions(
                instance_id, seq, at, source, kind, x, y, label, target_id, method, digest
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                instance_id,
                resolved_seq,
                at or now_rfc3339(),
                source,
                kind,
                x,
                y,
                label,
                target_id,
                method,
                digest,
            ),
        )
    return resolved_seq


def list_instance_actions(
    instance_id: str,
    *,
    limit: int = 200,
    after_seq: int = 0,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """动作历史：按 seq 升序返回最近 `limit` 条（`after_seq` 便于增量拉取）。"""
    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT * FROM instance_actions WHERE instance_id = ? AND seq > ?"
        " ORDER BY seq DESC LIMIT ?",
        (instance_id, int(after_seq), max(1, int(limit))),
    ).fetchall()
    return [dict(row) for row in reversed(rows)]


def purge_instance_actions(
    *, before: str, db_path: str | Path | None = None
) -> int:
    """清理过期动作（需求文档 §6：instance_actions 保留 7 天）；返回删除行数。"""
    conn = get_connection(db_path)
    with transaction(conn, immediate=True):
        cursor = _execute(
            conn, "DELETE FROM instance_actions WHERE at < ?", (before,)
        )
        return int(cursor.rowcount or 0)


# --------------------------------------------------------------------------- #
# browser_installs（浏览器供给 T9，schema v3）
#
# 约定（计划书 §7.1 / §7.2）：
# - **独立落库**：不复用 tasks（任务列表与结果最小集字段保持原样），
#   状态机用 browser_provision.types.INSTALL_STATES 的同一套词表；
# - 细分失败一律写在 `reason`（details.reason 的库内来源），`err_code` 只是
#   由 errors.error_code_for(reason) 派生的既有错误码，**不入错误码表**；
# - 父进程只读/改状态，真正的下载与解压发生在子进程（子进程用本模块同一组函数
#   写自己的进度，WAL + busy_timeout 让父子并发写不互斥失败）。
# --------------------------------------------------------------------------- #

#: 安装任务状态全集（与 `browser_provision.types.INSTALL_STATES` 逐字一致）
BROWSER_INSTALL_STATES: Final[tuple[str, ...]] = (
    "idle",
    "precheck",
    "downloading",
    "verifying",
    "extracting",
    "registering",
    "probing",
    "retrying",
    "ready",
    "failed",
    "cancelled",
)
#: 终态：落终态后 SSE 发完一帧即结束，状态不再变化
BROWSER_INSTALL_TERMINAL_STATES: Final[frozenset[str]] = frozenset(
    {"ready", "failed", "cancelled"}
)
#: 活动态 = 既非终态又非 idle（idle 只出现在 dry-run 收尾）
BROWSER_INSTALL_ACTIVE_STATES: Final[tuple[str, ...]] = tuple(
    state
    for state in BROWSER_INSTALL_STATES
    if state not in BROWSER_INSTALL_TERMINAL_STATES and state != "idle"
)
#: `update_browser_install` 的可写列白名单（拼 SQL 前先过滤，避免注入与拼错列）
BROWSER_INSTALL_COLUMNS: Final[tuple[str, ...]] = (
    "engine",
    "source",
    "version",
    "mirror",
    "offline_dir",
    "state",
    "progress",
    "bytes_done",
    "bytes_total",
    "message",
    "reason",
    "err_code",
    "path",
    "pid",
    "exit_code",
    "token_id",
    "client_ip",
    "request_id",
    "started_at",
    "finished_at",
)


def new_browser_job_id() -> str:
    """生成安装任务 ID（`bjob_` + 12 位 hex，与 tsk_/ins_ 前缀风格一致）。"""
    return f"bjob_{uuid4().hex[:12]}"


def create_browser_install(
    *,
    engine: str,
    source: str = "managed",
    version: str | None = None,
    mirror: str | None = None,
    offline_dir: str | None = None,
    state: str = "precheck",
    message: str | None = None,
    token_id: str | None = None,
    client_ip: str | None = None,
    request_id: str | None = None,
    job_id: str | None = None,
    db_path: str | Path | None = None,
) -> str:
    """登记一条安装任务（父进程在受理时调用），返回 job_id。"""
    if state not in BROWSER_INSTALL_STATES:
        raise ValueError(f"未知安装状态：{state!r}")
    resolved_id = job_id or new_browser_job_id()
    stamp = now_rfc3339()
    conn = get_connection(db_path)
    with transaction(conn, immediate=True):
        _execute(
            conn,
            """
            INSERT INTO browser_installs(
                job_id, engine, source, version, mirror, offline_dir, state, progress,
                bytes_done, bytes_total, message, token_id, client_ip, request_id,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                resolved_id,
                engine,
                source,
                version,
                mirror,
                offline_dir,
                state,
                0.0,
                0,
                None,
                message,
                token_id,
                client_ip,
                request_id,
                stamp,
                stamp,
            ),
        )
    return resolved_id


def get_browser_install(
    job_id: str, db_path: str | Path | None = None
) -> dict[str, Any] | None:
    """按 job_id 取安装任务行（不存在返回 None）。"""
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT * FROM browser_installs WHERE job_id = ?", (str(job_id),)
    ).fetchone()
    return row_to_dict(row)


def update_browser_install(
    job_id: str,
    *,
    db_path: str | Path | None = None,
    state: str | None = None,
    progress: float | None = None,
    version: str | None = None,
    bytes_done: int | None = None,
    bytes_total: int | None = None,
    message: str | None = None,
    reason: str | None = None,
    err_code: str | None = None,
    path: str | None = None,
    pid: int | None = None,
    exit_code: int | None = None,
    started_at: str | None = None,
    finished_at: str | None = None,
) -> dict[str, Any] | None:
    """更新安装任务（父进程与子进程共用）；返回更新后的行。

    只写显式传入的字段：None 表示「不改」（清空 `reason` 请显式传空串）。
    落终态时自动补 `finished_at`；`progress` 夹到 [0, 1]。
    """
    if state is not None and state not in BROWSER_INSTALL_STATES:
        raise ValueError(f"未知安装状态：{state!r}")
    fields: dict[str, Any] = {}
    for column, value in (
        ("state", state),
        ("version", version),
        ("reason", reason),
        ("err_code", err_code),
        ("message", message),
        ("path", path),
        ("pid", pid),
        ("exit_code", exit_code),
        ("bytes_done", bytes_done),
        ("bytes_total", bytes_total),
        ("started_at", started_at),
        ("finished_at", finished_at),
    ):
        if value is not None and column in BROWSER_INSTALL_COLUMNS:
            fields[column] = value
    if progress is not None:
        fields["progress"] = min(1.0, max(0.0, float(progress)))
    if state is not None and state in BROWSER_INSTALL_TERMINAL_STATES:
        fields.setdefault("finished_at", now_rfc3339())
        if state == "ready":
            fields.setdefault("progress", 1.0)
            fields.setdefault("reason", "")
    if not fields:
        return get_browser_install(job_id, db_path)

    stamp = now_rfc3339()
    assignments = ", ".join(f"{column} = ?" for column in fields)
    params = [*fields.values(), stamp, str(job_id)]
    conn = get_connection(db_path)
    with transaction(conn, immediate=True):
        _execute(
            conn,
            f"UPDATE browser_installs SET {assignments}, updated_at = ? WHERE job_id = ?",
            params,
        )
    return get_browser_install(job_id, db_path)


def active_browser_install(
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """取当前活动安装任务（单飞判据：有活动任务时再装 → 429 install_in_progress）。"""
    placeholders = ",".join("?" for _ in BROWSER_INSTALL_ACTIVE_STATES)
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT * FROM browser_installs"
        f" WHERE state IN ({placeholders}) ORDER BY created_at LIMIT 1",
        tuple(BROWSER_INSTALL_ACTIVE_STATES),
    ).fetchone()
    return row_to_dict(row)


def recover_unfinished_browser_installs(
    db_path: str | Path | None = None,
) -> int:
    """服务启动时把残留活动态安装任务标 cancelled（父进程没了，子进程也不该在跑）。

    返回被改写的行数；`cancelled` 是既有状态词表与既有 reason，不新增错误码。
    """
    placeholders = ",".join("?" for _ in BROWSER_INSTALL_ACTIVE_STATES)
    stamp = now_rfc3339()
    conn = get_connection(db_path)
    with transaction(conn, immediate=True):
        cursor = _execute(
            conn,
            "UPDATE browser_installs SET state = ?, reason = ?, err_code = ?,"
            " message = ?, finished_at = ?, updated_at = ?"
            f" WHERE state IN ({placeholders})",
            (
                "cancelled",
                "cancelled",
                "internal_error",
                "服务重启，安装任务已中断；请重新发起安装",
                stamp,
                stamp,
                *BROWSER_INSTALL_ACTIVE_STATES,
            ),
        )
    return int(cursor.rowcount or 0)


def count_browser_installs(db_path: str | Path | None = None) -> int:
    """安装任务总数（诊断/测试用）。"""
    try:
        return _count("SELECT COUNT(*) FROM browser_installs", (), db_path)
    except sqlite3.Error:  # pragma: no cover - 表尚未建好
        return 0
