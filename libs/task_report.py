"""任务运行上粉记录 JSON 报告。"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

REPORT_SUFFIX = "上粉记录.json"


SCAN_MODE_LABELS = {
    "wechat": "微信",
    "browser": "浏览器",
    "qq": "QQ",
}


def scan_mode_label(scan_mode: str | None) -> str:
    return SCAN_MODE_LABELS.get(str(scan_mode or "wechat"), "微信")


def safe_report_tag(tag: str | None) -> str:
    text = str(tag or "task").strip() or "task"
    return re.sub(r'[\\/:*?"<>|\r\n]+', "_", text)


def build_task_report_path(
    report_dir: str | Path,
    tag: str | None,
    started_at: datetime | None = None,
) -> Path:
    started_at = started_at or datetime.now()
    filename = (
        f"{safe_report_tag(tag)}---"
        f"{started_at.strftime('%Y-%m-%d_%H-%M')}_{REPORT_SUFFIX}"
    )
    return Path(report_dir) / filename


def make_task_report_record(
    *,
    timestamp: datetime | None = None,
    tag: str | None,
    url: str | None,
    scan_mode: str | None,
    dwell_seconds: int | float | str | None,
    clicked: bool = False,
    auto_clicked: bool = False,
    user_agent: str | None,
    scan_count: int | str | None,
    outbound_ip: str | None,
    auto_captcha: bool = False,
    device_info: str | None = "",
) -> dict[str, Any]:
    return {
        "时间戳": (timestamp or datetime.now()).strftime("%Y-%m-%d %H:%M:%S"),
        "窗口标识": str(tag or ""),
        "访问地址": str(url or ""),
        "访问模式": scan_mode_label(scan_mode),
        "停留时间": int(float(dwell_seconds or 0)),
        "是否点击": bool(clicked),
        "自动点击": bool(auto_clicked),
        "UA": str(user_agent or ""),
        "扫码次数": int(float(scan_count or 0)),
        "出口地址": str(outbound_ip or ""),
        "自动验证码": bool(auto_captcha),
        "设备信息": str(device_info or ""),
    }


def append_task_report_record(report_path: str | Path, record: dict[str, Any]) -> Path:
    path = Path(report_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    records: list[Any] = []
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                records = loaded
        except json.JSONDecodeError:
            records = []
    records.append(record)
    path.write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path
