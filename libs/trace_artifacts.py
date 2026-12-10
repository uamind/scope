from __future__ import annotations

import re
import weakref
from datetime import datetime
from pathlib import Path
from typing import Any

from libs.logtools import RUNNING_PATH

_PAGE_TRACE_DIRS: weakref.WeakKeyDictionary[Any, Path] = weakref.WeakKeyDictionary()
TRACE_SCREENSHOT_DIR_NAME = "screenshots"


def set_page_trace_dir(page, trace_dir: str | Path | None) -> None:
    """Bind a Playwright page to its task output directory, e.g. 1/, 2/, 3/."""
    if page is None or not trace_dir:
        return
    path = Path(trace_dir)
    try:
        path.mkdir(parents=True, exist_ok=True)
    except Exception:
        return
    try:
        setattr(page, "_kunkun_trace_dir", str(path))
    except Exception:
        pass
    try:
        _PAGE_TRACE_DIRS[page] = path
    except Exception:
        pass


def get_page_trace_dir(page=None) -> Path:
    """Resolve the current task output directory.

    Runtime code should call set_page_trace_dir(page, tPath) so screenshots land in
    the current task folder. If unavailable, fall back to RUNNING_PATH only for
    safety; do not use the old global simulate_click_screenshots directory.
    """
    if page is not None:
        raw = getattr(page, "_kunkun_trace_dir", None)
        if raw:
            return Path(raw)
        try:
            mapped = _PAGE_TRACE_DIRS.get(page)
            if mapped is not None:
                return mapped
        except Exception:
            pass
    return Path(RUNNING_PATH)


def artifact_dir(page=None) -> Path:
    path = get_page_trace_dir(page) / TRACE_SCREENSHOT_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def artifact_path(prefix: str, suffix: str = ".jpeg", page=None) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    safe_prefix = re.sub(r"[^0-9A-Za-z_.\-\u4e00-\u9fff]+", "_", str(prefix or "trace"))
    if not suffix.startswith("."):
        suffix = f".{suffix}"
    return artifact_dir(page) / f"{timestamp}_{safe_prefix}{suffix}"


def write_artifact_bytes(image_bytes, prefix: str, page=None) -> str:
    suffix = (
        ".jpeg"
        if isinstance(image_bytes, (bytes, bytearray))
        and image_bytes[:2] == b"\xff\xd8"
        else ".png"
    )
    path = artifact_path(prefix, suffix, page)
    if isinstance(image_bytes, (bytes, bytearray)):
        path.write_bytes(image_bytes)
    else:
        path.write_bytes(b"")
    return str(path)


def write_artifact_text(
    text: str, prefix: str, page=None, suffix: str = ".json"
) -> str:
    path = artifact_path(prefix, suffix, page)
    path.write_text(text, encoding="utf-8")
    return str(path)
