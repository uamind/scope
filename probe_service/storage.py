"""探针数据 SQLite 持久化存储引擎。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any
from pathlib import Path

from probe_service.config import DB_PATH
from probe_service.models import ProbePayload, SampleSummary


def get_db_connection(db_path: Path | None = None) -> sqlite3.Connection:
    target_path = db_path or DB_PATH
    conn = sqlite3.connect(str(target_path))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: Path | None = None) -> None:
    """初始化 SQLite 数据表结构。"""
    with get_db_connection(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS probe_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                client_ip TEXT NOT NULL,
                user_agent TEXT NOT NULL,
                os_name TEXT NOT NULL,
                browser_name TEXT NOT NULL,
                app_detected TEXT NOT NULL,
                vendor TEXT NOT NULL,
                renderer TEXT NOT NULL,
                screen_resolution TEXT NOT NULL,
                pixel_ratio REAL NOT NULL,
                http_headers TEXT NOT NULL,
                raw_payload TEXT NOT NULL
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_samples_created ON probe_samples(created_at);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_samples_app ON probe_samples(app_detected);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_samples_os ON probe_samples(os_name);")
        conn.commit()


def detect_os_and_browser(ua: str) -> tuple[str, str, str]:
    """从 User-Agent 智能分析操作系统、内核与宿主 APP。"""
    ua_lower = ua.lower()

    # 1. 操作系统
    if "iphone" in ua_lower or "ipad" in ua_lower or "ipod" in ua_lower:
        os_name = "iOS"
    elif "android" in ua_lower:
        os_name = "Android"
    elif "windows" in ua_lower:
        os_name = "Windows"
    elif "mac os" in ua_lower or "macintosh" in ua_lower:
        os_name = "macOS"
    elif "linux" in ua_lower:
        os_name = "Linux"
    else:
        os_name = "Unknown"

    # 2. 宿主 App 识别
    if "micromessenger" in ua_lower or "wechat" in ua_lower:
        app_detected = "WeChat"
    elif "soulapp" in ua_lower or "soulbegin" in ua_lower:
        app_detected = "Soul"
    elif "qq/" in ua_lower or "mqqbrowser" in ua_lower:
        app_detected = "QQ"
    elif "bytedance" in ua_lower or "aweme" in ua_lower or "douyin" in ua_lower:
        app_detected = "Douyin"
    elif "redbook" in ua_lower or "xhs" in ua_lower:
        app_detected = "Xiaohongshu"
    elif "weibo" in ua_lower:
        app_detected = "Weibo"
    elif "alipay" in ua_lower:
        app_detected = "Alipay"
    elif "dingtalk" in ua_lower:
        app_detected = "DingTalk"
    elif "quark" in ua_lower:
        app_detected = "Quark"
    elif "ucbrowser" in ua_lower:
        app_detected = "UCBrowser"
    elif "baiduboxapp" in ua_lower:
        app_detected = "BaiduBox"
    else:
        app_detected = "Standard Browser"

    # 3. 浏览器内核
    if "chrome" in ua_lower or "crios" in ua_lower:
        browser_name = "Chrome/Blink"
    elif "safari" in ua_lower and "chrome" not in ua_lower:
        browser_name = "Safari/WebKit"
    elif "firefox" in ua_lower or "fxios" in ua_lower:
        browser_name = "Firefox/Gecko"
    else:
        browser_name = "Other"

    return os_name, browser_name, app_detected


def save_probe_sample(
    payload: ProbePayload,
    client_ip: str,
    http_headers: dict[str, str],
    db_path: Path | None = None,
) -> int:
    """持久化一条采集到的真机探针数据，返回自增 ID。"""
    init_db(db_path)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ua = str(payload.navigator.get("userAgent") or http_headers.get("user-agent") or "").strip()

    os_name, browser_name, app_detected = detect_os_and_browser(ua)

    # 补充从 hostApp 探测出的 APP 特征
    host_bridges = payload.hostApp.get("bridges", {})
    if host_bridges.get("soulAppDetected") or payload.hostApp.get("hasSoulDevice"):
        app_detected = "Soul"
    elif host_bridges.get("wechatDetected"):
        app_detected = "WeChat"
    elif host_bridges.get("qqDetected"):
        app_detected = "QQ"
    elif host_bridges.get("douyinDetected"):
        app_detected = "Douyin"

    # 提取屏幕分辨率
    sw = payload.screen.get("width", 0)
    sh = payload.screen.get("height", 0)
    screen_res = f"{sw}x{sh}" if sw and sh else "Unknown"
    pixel_ratio = float(payload.windowProps.get("devicePixelRatio") or payload.screen.get("devicePixelRatio") or 1.0)

    # 提取 WebGL 供应商与渲染器
    gl_data = payload.webgl or payload.webgl2 or {}
    vendor = str(gl_data.get("unmaskedVendor") or gl_data.get("vendor") or "Unknown")
    renderer = str(gl_data.get("unmaskedRenderer") or gl_data.get("renderer") or "Unknown")

    raw_json_dict = payload.model_dump()
    raw_json_dict["serverMeta"] = {
        "clientIp": client_ip,
        "receivedAt": now_str,
        "httpHeaders": http_headers,
    }
    raw_payload = json.dumps(raw_json_dict, ensure_ascii=False)

    with get_db_connection(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO probe_samples (
                session_id, created_at, client_ip, user_agent,
                os_name, browser_name, app_detected,
                vendor, renderer, screen_resolution, pixel_ratio,
                http_headers, raw_payload
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.sessionId,
                now_str,
                client_ip,
                ua,
                os_name,
                browser_name,
                app_detected,
                vendor,
                renderer,
                screen_res,
                pixel_ratio,
                json.dumps(http_headers, ensure_ascii=False),
                raw_payload,
            ),
        )
        sample_id = cursor.lastrowid
        conn.commit()
        return sample_id


def list_samples(
    limit: int = 50,
    offset: int = 0,
    app_filter: str | None = None,
    os_filter: str | None = None,
    db_path: Path | None = None,
) -> tuple[list[SampleSummary], int]:
    """分页查询采集样本概要列表。"""
    init_db(db_path)
    conditions = []
    params: list[Any] = []

    if app_filter:
        conditions.append("app_detected = ?")
        params.append(app_filter)
    if os_filter:
        conditions.append("os_name = ?")
        params.append(os_filter)

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    with get_db_connection(db_path) as conn:
        count_cur = conn.execute(f"SELECT COUNT(*) FROM probe_samples {where_clause}", params)
        total = count_cur.fetchone()[0]

        query = f"""
            SELECT id, session_id, created_at, client_ip, user_agent,
                   os_name, browser_name, app_detected,
                   vendor, renderer, screen_resolution, pixel_ratio
            FROM probe_samples
            {where_clause}
            ORDER BY id DESC
            LIMIT ? OFFSET ?
        """
        rows = conn.execute(query, [*params, limit, offset]).fetchall()

    samples = [
        SampleSummary(
            id=row["id"],
            session_id=row["session_id"],
            created_at=row["created_at"],
            client_ip=row["client_ip"],
            user_agent=row["user_agent"],
            os_name=row["os_name"],
            browser_name=row["browser_name"],
            app_detected=row["app_detected"],
            vendor=row["vendor"],
            renderer=row["renderer"],
            screen_resolution=row["screen_resolution"],
            pixel_ratio=row["pixel_ratio"],
        )
        for row in rows
    ]
    return samples, total


def get_sample_by_id(sample_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    """根据 ID 获取单个样本的完整原始 JSON。"""
    init_db(db_path)
    with get_db_connection(db_path) as conn:
        row = conn.execute("SELECT raw_payload FROM probe_samples WHERE id = ?", (sample_id,)).fetchone()
        if not row:
            return None
        return json.loads(row["raw_payload"])


def delete_sample_by_id(sample_id: int, db_path: Path | None = None) -> bool:
    """删除指定的采集记录。"""
    init_db(db_path)
    with get_db_connection(db_path) as conn:
        cursor = conn.execute("DELETE FROM probe_samples WHERE id = ?", (sample_id,))
        conn.commit()
        return cursor.rowcount > 0


def get_stats(db_path: Path | None = None) -> dict[str, Any]:
    """统计概览：总数、OS 分布、App 渠道分布。"""
    init_db(db_path)
    with get_db_connection(db_path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM probe_samples").fetchone()[0]
        os_rows = conn.execute("SELECT os_name, COUNT(*) as cnt FROM probe_samples GROUP BY os_name ORDER BY cnt DESC").fetchall()
        app_rows = conn.execute("SELECT app_detected, COUNT(*) as cnt FROM probe_samples GROUP BY app_detected ORDER BY cnt DESC").fetchall()

    return {
        "totalSamples": total,
        "osBreakdown": {row["os_name"]: row["cnt"] for row in os_rows},
        "appBreakdown": {row["app_detected"]: row["cnt"] for row in app_rows},
    }
