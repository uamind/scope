"""将探针采集的真实样本导出为 KunKun 设备池标准格式。"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from probe_service.config import KUNKUN_DECODE_FILE
from probe_service.storage import get_sample_by_id


def convert_sample_to_kunkun_device(sample_dict: dict[str, Any]) -> dict[str, Any]:
    """将探针原始 Payload 转换为 KunKun 单台设备标准格式。"""
    nav = sample_dict.get("navigator", {})
    screen = sample_dict.get("screen", {})
    win = sample_dict.get("windowProps", {})
    gl = sample_dict.get("webgl", {}) or sample_dict.get("webgl2", {})

    ua = str(nav.get("userAgent") or "").strip()
    is_ios = "iPhone" in ua or "iPad" in ua or "iPod" in ua
    platform = str(nav.get("platform") or ("iPhone" if is_ios else "Linux aarch64"))

    # 解析系统大版本
    if is_ios:
        m_ios = re.search(r"CPU iPhone OS ([0-9_]+) like", ua)
        version = m_ios.group(1).replace("_", ".") if m_ios else "18.7"
        system = "iOS"
    else:
        m_android = re.search(r"Android ([0-9.]+);", ua)
        version = m_android.group(1) if m_android else "16"
        system = "Android"

    # 环境字符串 (environment)
    m_env = re.search(r"\(([^)]+)\)", ua)
    environment = m_env.group(1) if m_env else ("iPhone; CPU iPhone OS 18_7 like Mac OS X" if is_ios else f"Linux; Android {version}; wv")

    # 识别浏览器类型标识
    if "SoulApp" in ua or "SoulBegin" in ua:
        browser = "SoulApp"
    elif "MicroMessenger" in ua:
        browser = "MicroMessenger"
    elif "QQ/" in ua or "MQQBrowser" in ua:
        browser = "QQ"
    else:
        browser = "Browser"

    width = int(screen.get("width") or (390 if is_ios else 393))
    height = int(screen.get("height") or (844 if is_ios else 873))
    pixel_ratio = float(win.get("devicePixelRatio") or screen.get("devicePixelRatio") or 3.0)
    color_depth = int(screen.get("colorDepth") or 24)

    vendor = str(gl.get("unmaskedVendor") or gl.get("vendor") or ("Apple Inc." if is_ios else "Qualcomm"))
    renderer = str(gl.get("unmaskedRenderer") or gl.get("renderer") or ("Apple GPU" if is_ios else "Adreno (TM) 740"))

    cpu = int(nav.get("hardwareConcurrency") or (6 if is_ios else 8))
    max_texture_size = int(gl.get("maxTextureSize") or (16384 if is_ios else 8192))

    return {
        "userAgent": ua,
        "version": version,
        "platform": platform,
        "width": width,
        "height": height,
        "environment": environment,
        "system": system,
        "browser": browser,
        "mediaType": "maybe;maybe;maybe;maybe;maybe;maybe;probably;maybe;maybe;maybe;",
        "isIncognito": False,
        "vendor": vendor,
        "renderer": renderer,
        "angleRenderer": "WebKit WebGL",
        "webkitVendor": "WebKit",
        "webglVersion": "WebGL 1.0",
        "glslVersion": "WebGL GLSL ES 1.0 (1.0)" if is_ios else "WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)",
        "maxTextureSize": max_texture_size,
        "pixelRatio": pixel_ratio,
        "colorDepth": color_depth,
        "cpu": cpu,
    }


def export_samples_to_kunkun_format(
    sample_ids: list[int],
    target_mode: str = "auto",
    append_to_file: bool = False,
    decode_file: Path | None = None,
) -> dict[str, Any]:
    """批量导出选定样本，并可按需直接追加到 KunKun 设备池中。"""
    target_file = decode_file or KUNKUN_DECODE_FILE
    grouped_result: dict[str, dict[str, list[dict[str, Any]]]] = {}

    for sid in sample_ids:
        raw_dict = get_sample_by_id(sid)
        if not raw_dict:
            continue
        dev = convert_sample_to_kunkun_device(raw_dict)
        ua = dev["userAgent"]

        # 决定模式分类
        if target_mode != "auto":
            mode = target_mode
        else:
            if "SoulApp" in ua or "SoulBegin" in ua:
                mode = "soul"
            elif "MicroMessenger" in ua:
                mode = "wechat"
            elif "QQ/" in ua or "MQQBrowser" in ua:
                mode = "qq"
            else:
                mode = "browser"

        group = "iphone" if dev["system"] == "iOS" else "android"

        mode_dict = grouped_result.setdefault(mode, {"android": [], "iphone": []})
        mode_dict[group].append(dev)

    if append_to_file and target_file.exists():
        data = json.loads(target_file.read_text(encoding="utf-8"))
        modes = data.setdefault("modes", {})

        for mode, pool in grouped_result.items():
            target_pool = modes.setdefault(mode, {"android": [], "iphone": []})
            for group, devs in pool.items():
                existing_uas = {d.get("userAgent") for d in target_pool.get(group, [])}
                for new_dev in devs:
                    if new_dev["userAgent"] not in existing_uas:
                        target_pool.setdefault(group, []).append(new_dev)
                        existing_uas.add(new_dev["userAgent"])

        # 保存根目录与 js/ 目录
        target_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        js_file = target_file.parent / "js" / target_file.name
        if js_file.exists():
            js_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    total_exported = sum(
        len(p.get("android", [])) + len(p.get("iphone", []))
        for p in grouped_result.values()
    )

    return {
        "success": True,
        "totalExported": total_exported,
        "modesExported": {
            m: {"android": len(p.get("android", [])), "iphone": len(p.get("iphone", []))}
            for m, p in grouped_result.items()
        },
        "appendedToFile": bool(append_to_file and target_file.exists()),
        "devices": grouped_result,
    }
