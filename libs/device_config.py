from __future__ import annotations

import copy
import json
import os
import random
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from cryptography.fernet import InvalidToken

from config.configs import DEVICE_CONFIG_DATA_FILE
from libs import jsonToEn
from libs.logtools import logger

DEVICE_CONFIG_ENCODE_FILE = "DeviceDataEncode.json"
DEVICE_CONFIG_SCHEMA_VERSION = 2
DEVICE_MODES = ("wechat", "browser", "qq", "soul")
DEVICE_GROUPS = ("android", "iphone")

DEVICE_SOURCE_ENV = "KUNKUN_DEVICE_SOURCE"
DEVICE_SOURCES = ("specs", "compiled", "legacy")
DEFAULT_DEVICE_SOURCE = "legacy"
COMPILED_DEVICE_CONFIG = Path("generated") / "device_config.v2.json"
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def get_device_source() -> str:
    """读取 KUNKUN_DEVICE_SOURCE；非法值回落默认 legacy 并告警。"""
    raw = os.environ.get(DEVICE_SOURCE_ENV, "").strip().lower()
    if not raw:
        return DEFAULT_DEVICE_SOURCE
    if raw not in DEVICE_SOURCES:
        logger.warning(
            "{}={} 非法，回落默认 {}（可选：{}）",
            DEVICE_SOURCE_ENV,
            raw,
            DEFAULT_DEVICE_SOURCE,
            ", ".join(DEVICE_SOURCES),
        )
        return DEFAULT_DEVICE_SOURCE
    return raw


def _specs_root(resource_dir: str | Path | None = None) -> Path:
    env_root = os.environ.get("KUNKUN_SPECS_ROOT", "").strip()
    candidates: list[Path] = []
    if env_root:
        candidates.append(Path(env_root).expanduser())
    if resource_dir:
        candidates.append(Path(resource_dir) / "specs")
    candidates.append(PROJECT_ROOT / "specs")
    for candidate in candidates:
        if (candidate / "models").is_dir() and (candidate / "schema").is_dir():
            return candidate
    return candidates[-1]


def _compiled_candidates(
    runtime_dir: str | Path, resource_dir: str | Path
) -> list[Path]:
    return [
        Path(runtime_dir) / COMPILED_DEVICE_CONFIG,
        Path(resource_dir) / COMPILED_DEVICE_CONFIG,
        PROJECT_ROOT / COMPILED_DEVICE_CONFIG,
    ]


def _compiled_device_config(
    runtime_dir: str | Path, resource_dir: str | Path
) -> Path | None:
    for candidate in _compiled_candidates(runtime_dir, resource_dir):
        if candidate.is_file():
            return candidate
    return None


def _resolve_legacy_device_config_file(
    runtime_dir: str | Path,
    resource_dir: str | Path,
    file_name: str,
) -> Path:
    runtime_file = Path(runtime_dir) / file_name
    if runtime_file.exists():
        return runtime_file
    resource_file = Path(resource_dir) / "js" / file_name
    if resource_file.exists():
        return resource_file

    if file_name != DEVICE_CONFIG_ENCODE_FILE:
        runtime_encode = Path(runtime_dir) / DEVICE_CONFIG_ENCODE_FILE
        if runtime_encode.exists():
            logger.info(
                "未找到 {}，回退使用加密设备配置: {}", file_name, runtime_encode
            )
            return runtime_encode
        resource_encode = Path(resource_dir) / "js" / DEVICE_CONFIG_ENCODE_FILE
        if resource_encode.exists():
            logger.info(
                "未找到 {}，回退使用加密设备配置: {}", file_name, resource_encode
            )
            return resource_encode
    return resource_file


def _specs_stamp(root: Path) -> tuple[tuple[str, int, int], ...]:
    entries: list[tuple[str, int, int]] = []
    for directory in ("models", "shells", "versions", "schema", "os", "hardware"):
        base = root / directory
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file():
                stat = path.stat()
                entries.append((str(path), stat.st_mtime_ns, stat.st_size))
    return tuple(entries)


@lru_cache(maxsize=4)
def _load_specs_config_cached(root_text: str, stamp: Any) -> dict:
    """specs 档：从 specs/ 现场编译出 v2 兼容视图（同一 stamp 只编译一次）。"""
    del stamp  # 仅参与缓存键
    root = Path(root_text)
    from libs import spec_registry
    from scripts.compile_specs import compile_specs_data

    models = spec_registry.load_models(specs_root=root)
    shells = spec_registry.load_shells(root)
    versions = spec_registry.load_versions(root)
    registries = spec_registry.load_registries(root)
    if not models or not shells:
        raise ValueError(f"specs 输入为空：models={len(models)} shells={len(shells)}")
    result = compile_specs_data(
        models,
        shells,
        versions,
        registries,
        specs_root=root,
    )
    return result.v2


_KEY_MAP = {
    "UserAgent": "userAgent",
    "Platform": "platform",
    "Width": "width",
    "Height": "height",
    "CPU": "cpu",
    "Vendor": "vendor",
    "Renderer": "renderer",
    "Angle": "angleRenderer",
    "Webkit": "webkitVendor",
    "WebglVersion": "webglVersion",
    "GlslVersion": "glslVersion",
    "MaxTextureSize": "maxTextureSize",
    "PixelRatio": "pixelRatio",
    "ColorDepth": "colorDepth",
    "MediaType": "mediaType",
    "IsIncognito": "isIncognito",
}


def is_soul_user_agent(user_agent: str | None) -> bool:
    ua = str(user_agent or "")
    return "SoulApp/" in ua or "SoulBegin" in ua or "SoulEnd" in ua


def is_qq_user_agent(user_agent: str | None) -> bool:
    ua = str(user_agent or "")
    if is_soul_user_agent(ua):
        return False
    return "QQ/" in ua or "MQQBrowser" in ua or " V1_AND_SQ_" in ua


def is_wechat_user_agent(user_agent: str | None) -> bool:
    ua = str(user_agent or "")
    return "MicroMessenger" in ua


def is_browser_user_agent(user_agent: str | None) -> bool:
    return (
        not is_wechat_user_agent(user_agent)
        and not is_qq_user_agent(user_agent)
        and not is_soul_user_agent(user_agent)
    )


def _is_ios_ua(ua: str) -> bool:
    return "iPhone" in ua or "iPad" in ua or "iPod" in ua


def _device_group(device: dict) -> str:
    ua = str(device.get("userAgent") or "")
    platform = str(device.get("platform") or "")
    return "iphone" if _is_ios_ua(ua) or platform in {"iPhone", "iPad"} else "android"


def normalize_device_record(record: dict, mode: str = "wechat") -> dict:
    """把旧版大小写混合字段统一成运行时使用的小驼峰字段。"""
    normalized = {}
    for key, value in dict(record or {}).items():
        normalized[_KEY_MAP.get(key, key)] = value

    ua = str(normalized.get("userAgent") or "").strip()
    if not ua:
        return normalized
    normalized.pop("originalUserAgent", None)

    if mode == "soul" or is_soul_user_agent(ua):
        normalized.update(
            {
                "userAgent": ua,
                "forceChromium": False,
            }
        )
        if _is_ios_ua(ua):
            normalized.setdefault("platform", "iPhone" if "iPad" not in ua else "iPad")
            normalized.setdefault("version", "18.7")
            normalized.setdefault("width", 390)
            normalized.setdefault("height", 844)
            normalized.setdefault("vendor", "Apple Inc.")
            normalized.setdefault("renderer", "Apple GPU")
            normalized.setdefault("angleRenderer", "WebKit WebGL")
            normalized.setdefault("webkitVendor", "WebKit")
            normalized.setdefault("webglVersion", "WebGL 1.0")
            normalized.setdefault("glslVersion", "WebGL GLSL ES 1.0 (1.0)")
            normalized.setdefault("maxTextureSize", 16384)
            normalized.setdefault("pixelRatio", 3.0)
            normalized.setdefault("colorDepth", 24)
        else:
            normalized.setdefault("platform", "Linux aarch64")
            normalized.setdefault("version", "16")
            normalized.setdefault("width", 393)
            normalized.setdefault("height", 873)
            normalized.setdefault("vendor", "Qualcomm")
            normalized.setdefault("renderer", "Adreno (TM) 740")
            normalized.setdefault("angleRenderer", "WebKit WebGL")
            normalized.setdefault("webkitVendor", "WebKit")
            normalized.setdefault("webglVersion", "WebGL 1.0 (OpenGL ES 2.0 Chromium)")
            normalized.setdefault(
                "glslVersion", "WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)"
            )
            normalized.setdefault("maxTextureSize", 8192)
            normalized.setdefault("pixelRatio", 3.0)
            normalized.setdefault("colorDepth", 24)
        return normalized

    if mode == "qq" or is_qq_user_agent(ua):
        normalized.update(
            {
                "userAgent": ua,
                "forceChromium": False,
            }
        )
        if _is_ios_ua(ua):
            normalized.setdefault("platform", "iPhone" if "iPad" not in ua else "iPad")
            normalized.setdefault("version", "17.6")
            normalized.setdefault("width", 390)
            normalized.setdefault("height", 844)
            normalized.setdefault("vendor", "Apple Inc.")
            normalized.setdefault("renderer", "Apple GPU")
            normalized.setdefault("angleRenderer", "WebKit WebGL")
            normalized.setdefault("webkitVendor", "WebKit")
            normalized.setdefault("webglVersion", "WebGL 1.0")
            normalized.setdefault("glslVersion", "WebGL GLSL ES 1.0 (1.0)")
            normalized.setdefault("maxTextureSize", 16384)
            normalized.setdefault("pixelRatio", 3.0)
            normalized.setdefault("colorDepth", 24)
        else:
            normalized.setdefault("platform", "Linux aarch64")
            normalized.setdefault("version", "4.0")
            normalized.setdefault("width", 393)
            normalized.setdefault("height", 873)
            normalized.setdefault("vendor", "Qualcomm")
            normalized.setdefault("renderer", "Adreno (TM) 730")
            normalized.setdefault("angleRenderer", "WebKit WebGL")
            normalized.setdefault("webkitVendor", "WebKit")
            normalized.setdefault("webglVersion", "WebGL 1.0 (OpenGL ES 2.0 Chromium)")
            normalized.setdefault(
                "glslVersion", "WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)"
            )
            normalized.setdefault("maxTextureSize", 8192)
            normalized.setdefault("pixelRatio", 3.0)
            normalized.setdefault("colorDepth", 24)
        return normalized

    normalized.setdefault("platform", "iPhone" if _is_ios_ua(ua) else "Linux aarch64")
    normalized.setdefault("width", 390 if _is_ios_ua(ua) else 393)
    normalized.setdefault("height", 844 if _is_ios_ua(ua) else 873)
    normalized.setdefault("pixelRatio", 3.0)
    normalized.setdefault("colorDepth", 24)
    return normalized


def make_browser_device(device: dict) -> dict:
    browser_device = copy.deepcopy(device)
    browser_device["scanMode"] = "browser"
    browser_device.pop("forceChromium", None)
    browser_device.pop("originalUserAgent", None)
    return browser_device


def _group_devices(devices: list[dict], mode: str) -> dict[str, list[dict]]:
    grouped = {"android": [], "iphone": []}
    for item in devices:
        device = normalize_device_record(item, mode=mode)
        if device.get("userAgent"):
            grouped[_device_group(device)].append(device)
    return grouped


def build_unified_device_config(
    android_devices: list[dict],
    iphone_devices: list[dict],
    qq_devices: list[dict],
    soul_devices: list[dict] | None = None,
) -> dict:
    wechat_devices = [*android_devices, *iphone_devices]
    wechat = _group_devices(wechat_devices, "wechat")
    browser = {
        group: [
            make_browser_device(device)
            for device in devices
            if is_browser_user_agent(device.get("userAgent"))
        ]
        for group, devices in wechat.items()
    }
    qq = _group_devices(qq_devices, "qq")
    modes = {"wechat": wechat, "browser": browser, "qq": qq}
    if soul_devices is not None:
        modes["soul"] = _group_devices(soul_devices, "soul")
    return {
        "schemaVersion": DEVICE_CONFIG_SCHEMA_VERSION,
        "modes": modes,
    }


def write_encrypted_device_config(path: str | Path, data) -> bool:
    """写入设备配置（明文 JSON，与 load_encrypted_device_config 对应）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return True


def load_encrypted_device_config(path: str | Path) -> Any:
    """读取设备配置：优先按明文 JSON 解析，失败时按 Fernet 密文解密。"""
    config_path = Path(path)
    try:
        return json.loads(config_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        try:
            return jsonToEn.unCode(str(config_path))
        except InvalidToken as decrypt_exc:
            raise ValueError(
                f"设备配置既不是有效明文 JSON，也无法解密: {config_path}"
            ) from decrypt_exc


def _load_specs_config(root: str | Path) -> dict:
    root_path = Path(root)
    try:
        return _load_specs_config_cached(str(root_path), _specs_stamp(root_path))
    except Exception as exc:
        raise ValueError(
            f"specs 编译失败: {root_path}（{type(exc).__name__}: {exc}）"
        ) from exc


def load_device_config(config_file: str | Path) -> dict:
    """读取设备配置：specs 目录现场编译；文件按 legacy/compiled 兼容读取。"""
    requested = Path(config_file)
    if requested.is_dir() and (requested / "models").is_dir():
        return _load_specs_config(requested)

    encode_path = requested.with_name(DEVICE_CONFIG_ENCODE_FILE)
    if requested.name == DEVICE_CONFIG_ENCODE_FILE:
        decode_path = requested.with_name(DEVICE_CONFIG_DATA_FILE)
        candidates = [requested]
    else:
        decode_path = requested
        candidates = [requested, encode_path]

    failures: list[str] = []
    for candidate in candidates:
        if not candidate.is_file():
            failures.append(f"{candidate}：文件不存在")
            continue
        try:
            data = load_encrypted_device_config(candidate)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            failures.append(f"{candidate}：{exc}")
            continue
        if isinstance(data, dict) and "modes" in data:
            if candidate != requested:
                logger.info(
                    "设备配置 {} 不可用，已回退使用加密配置: {}", requested, candidate
                )
            return data
        failures.append(f"{candidate}：设备配置格式不支持")

    detail = "；".join(failures)
    if not any(candidate.is_file() for candidate in candidates):
        raise FileNotFoundError(
            f"未找到设备配置文件: {decode_path}；加密配置: {encode_path}"
        )
    raise ValueError(f"设备配置无法加载: {decode_path} / {encode_path}（{detail}）")


def resolve_device_config_with_source(
    runtime_dir: str | Path,
    resource_dir: str | Path,
    file_name: str = DEVICE_CONFIG_DATA_FILE,
) -> tuple[Path, str]:
    """解析设备配置并返回实际生效源（source_effective）。

    优先级：
    1. 显式 specs / compiled 压过运行目录同名文件；
    2. legacy（未设置/非法）保持运行目录 > 内置 js/ > 加密配置；
    3. 显式源不可用时 WARNING 并回退 legacy，不静默。
    """
    source = get_device_source()
    if file_name == DEVICE_CONFIG_DATA_FILE:
        if source == "specs":
            specs_root = _specs_root(resource_dir)
            if (specs_root / "models").is_dir() and (specs_root / "schema").is_dir():
                logger.info(
                    "设备源 source_effective=specs path={}（显式开关压过运行目录同名文件）",
                    specs_root,
                )
                return specs_root, "specs"
            logger.warning(
                "显式 KUNKUN_DEVICE_SOURCE=specs 找不到可用 specs/（{}），"
                "回退 legacy，不静默",
                specs_root,
            )
        elif source == "compiled":
            compiled = _compiled_device_config(runtime_dir, resource_dir)
            if compiled is not None:
                logger.info(
                    "设备源 source_effective=compiled path={}（显式开关压过运行目录同名文件）",
                    compiled,
                )
                return compiled, "compiled"
            logger.warning(
                "显式 KUNKUN_DEVICE_SOURCE=compiled 找不到 {}，回退 legacy"
                "（运行目录 > 内置 js/ > 加密），不静默",
                COMPILED_DEVICE_CONFIG,
            )
    path = _resolve_legacy_device_config_file(runtime_dir, resource_dir, file_name)
    logger.info("设备源 source_effective=legacy path={}", path)
    return path, "legacy"


def resolve_device_config_file(
    runtime_dir: str | Path,
    resource_dir: str | Path,
    file_name: str = DEVICE_CONFIG_DATA_FILE,
) -> Path:
    """解析设备配置文件路径；兼容旧调用，实际源见 resolve_device_config_with_source。"""
    path, _source = resolve_device_config_with_source(
        runtime_dir, resource_dir, file_name
    )
    return path


FINGERPRINT_REQUIRED_FIELDS = ("width", "height", "renderer")
_FINGERPRINT_FIELD_ALIASES = {
    "width": ("width", "Width"),
    "height": ("height", "Height"),
    "renderer": ("renderer", "Renderer"),
}


def _raw_field_present(item: Mapping[str, Any], field: str) -> bool:
    for key in _FINGERPRINT_FIELD_ALIASES[field]:
        if key not in item:
            continue
        value = item[key]
        if value is not None and str(value).strip() != "":
            return True
    return False


def _pool_source(config_file: str | Path) -> str:
    path = Path(config_file)
    if path.is_dir() and (path / "models").is_dir():
        return "specs"
    if path.name == COMPILED_DEVICE_CONFIG.name and path.parent.name == "generated":
        return "compiled"
    source = get_device_source()
    # 显式源回退后拿到的是 legacy 路径：按实际生效源处理，避免误过滤/误报。
    return "legacy" if source in {"compiled", "specs"} else source


def load_device_pool_with_stats(
    mode: str,
    config_file: str | Path,
    *,
    config: dict | None = None,
) -> tuple[dict[str, list[dict]], dict[str, Any]]:
    """读取设备池，并按 source 过滤不可用于指纹注入的行。

    source ∈ {compiled, specs} 时，缺 width/height/renderer 的行无法支撑
    Playwright/KunScan 的 int(...) 硬取值，直接丢弃并计数；legacy 保持今天行为。
    """
    source = _pool_source(config_file)
    config = config if config is not None else load_device_config(config_file)
    mode = mode if mode in DEVICE_MODES else "wechat"
    pool = config.get("modes", {}).get(mode) or config.get("modes", {}).get("wechat")
    stats: dict[str, Any] = {
        "source": source,
        "source_effective": source,
        "mode": mode,
        "candidates": 0,
        "kept": 0,
        "removed": 0,
        "removed_by_group": {},
        "removed_by_field": {},
    }
    result: dict[str, list[dict]] = {}
    for group in DEVICE_GROUPS:
        raw_items = pool.get(group, []) if isinstance(pool, dict) else []
        stats["candidates"] += len(raw_items)
        if source not in {"compiled", "specs"}:
            result[group] = [
                normalize_device_record(item, mode=mode) for item in raw_items
            ]
            stats["kept"] += len(result[group])
            continue
        kept: list[dict] = []
        removed = 0
        for item in raw_items:
            if not isinstance(item, Mapping):
                removed += 1
                stats["removed_by_group"][group] = (
                    stats["removed_by_group"].get(group, 0) + 1
                )
                stats["removed_by_field"]["not_object"] = (
                    stats["removed_by_field"].get("not_object", 0) + 1
                )
                continue
            missing = [
                field
                for field in FINGERPRINT_REQUIRED_FIELDS
                if not _raw_field_present(item, field)
            ]
            if missing:
                removed += 1
                stats["removed_by_group"][group] = (
                    stats["removed_by_group"].get(group, 0) + 1
                )
                for field in missing:
                    stats["removed_by_field"][field] = (
                        stats["removed_by_field"].get(field, 0) + 1
                    )
                continue
            kept.append(normalize_device_record(item, mode=mode))
        result[group] = kept
        stats["kept"] += len(kept)
        stats["removed"] += removed
    if stats["removed"]:
        logger.warning(
            "设备源 {} 剔除 {} 行：缺 width/height/renderer，无法支撑指纹注入"
            "（mode={}，分组={}，字段={}）；等 S3/S4 采集或改用 legacy",
            source,
            stats["removed"],
            mode,
            stats["removed_by_group"],
            stats["removed_by_field"],
        )
    return result, stats


def load_device_pool(
    mode: str,
    config_file: str | Path,
) -> dict[str, list[dict]]:
    pool, _stats = load_device_pool_with_stats(mode, config_file)
    return pool


def _replace_net_type(device: dict, net_type_wifi: bool) -> dict:
    result = copy.deepcopy(device)
    ua = str(result.get("userAgent") or "")
    net_type = (
        "NetType/WIFI" if net_type_wifi else random.choice(["NetType/4G", "NetType/5G"])
    )
    for old in ("NetType/4G", "NetType/5G", "NetType/WIFI"):
        if old in ua:
            result["userAgent"] = ua.replace(old, net_type)
            break
    if "SoulBegin-iOS-" in ua and "-SoulEnd" in ua:
        soul_net = "WIFI" if net_type_wifi else random.choice(["5G", "4G"])
        result["userAgent"] = re.sub(
            r"(SoulBegin-iOS-[0-9.]+-)[A-Za-z0-9]+(-SoulEnd)",
            rf"\g<1>{soul_net}\g<2>",
            result["userAgent"],
        )
    return result


def _replace_wechat_version(
    device: dict,
    android_wechat_ver: str,
    iphone_wechat_ver: str,
    no_edit_wechat_ver: bool,
) -> dict:
    result = copy.deepcopy(device)
    if no_edit_wechat_ver:
        return result
    ua = str(result.get("userAgent") or "")
    if "MicroMessenger/" not in ua:
        return result
    current = ua.split("MicroMessenger/", 1)[1].split()[0]
    big_ver = current.split("(", 1)[0]
    target = (
        iphone_wechat_ver if _device_group(result) == "iphone" else android_wechat_ver
    )
    if target and big_ver in target:
        result["userAgent"] = ua.replace(current, target, 1)
    return result


def _pick_devices(
    pool: dict[str, list[dict]], task_count: int, android_count: float
) -> tuple[list[dict], int]:
    task_count = max(1, int(task_count))
    android_num = round(task_count * float(android_count))
    android_num = max(0, min(task_count, int(android_num)))
    iphone_num = task_count - android_num
    selected: list[dict] = []
    for group, count in (("android", android_num), ("iphone", iphone_num)):
        devices = pool.get(group, [])
        if devices:
            selected.extend(copy.deepcopy(random.choice(devices)) for _ in range(count))
    all_devices = [*pool.get("android", []), *pool.get("iphone", [])]
    while len(selected) < task_count and all_devices:
        selected.append(copy.deepcopy(random.choice(all_devices)))
    random.shuffle(selected)
    return selected[:task_count], sum(
        1 for item in selected[:task_count] if _device_group(item) == "android"
    )


def select_devices_for_mode(
    mode: str,
    task_count: int,
    android_count: float,
    config_file: str | Path,
    android_wechat_ver: str = "",
    iphone_wechat_ver: str = "",
    net_type_wifi: bool = True,
    no_edit_wechat_ver: bool = False,
) -> tuple[list[dict], int]:
    pool = load_device_pool(mode, config_file)
    selected, android_num = _pick_devices(pool, task_count, android_count)
    result = []
    for device in selected:
        device = _replace_net_type(device, net_type_wifi)
        if mode == "wechat":
            device = _replace_wechat_version(
                device, android_wechat_ver, iphone_wechat_ver, no_edit_wechat_ver
            )
        result.append(device)
    return result, android_num


def _xlsx_cell_value(cell, shared_strings):
    namespace = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    cell_type = cell.attrib.get("t")
    if cell_type == "inlineStr":
        text_node = cell.find(f".//{namespace}t")
        return (
            text_node.text
            if text_node is not None and text_node.text is not None
            else ""
        )
    value_node = cell.find(f"{namespace}v")
    if value_node is None or value_node.text is None:
        return ""
    if cell_type == "s":
        try:
            return shared_strings[int(value_node.text)]
        except (ValueError, IndexError):
            return ""
    return value_node.text


def read_xlsx_rows(xlsx_path: str | Path):
    namespace = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

    def column_index(cell_ref):
        letters = "".join(ch for ch in str(cell_ref) if ch.isalpha())
        index = 0
        for letter in letters:
            index = index * 26 + (ord(letter.upper()) - ord("A") + 1)
        return max(0, index - 1)

    with zipfile.ZipFile(xlsx_path) as workbook:
        shared_strings = []
        if "xl/sharedStrings.xml" in workbook.namelist():
            shared_root = ET.fromstring(workbook.read("xl/sharedStrings.xml"))
            for item in shared_root.findall(f"{namespace}si"):
                shared_strings.append(
                    "".join(
                        text.text or "" for text in item.findall(f".//{namespace}t")
                    )
                )
        sheet_root = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
        for row in sheet_root.findall(f".//{namespace}row"):
            values = []
            for cell in row.findall(f"{namespace}c"):
                idx = column_index(cell.attrib.get("r", ""))
                while len(values) <= idx:
                    values.append("")
                values[idx] = _xlsx_cell_value(cell, shared_strings)
            yield values


def load_qq_devices_from_xlsx(qq_data_dir: str | Path) -> list[dict]:
    qq_data_dir = Path(qq_data_dir)
    if not qq_data_dir.exists():
        logger.info("QQ UA 数据目录不存在: {}", qq_data_dir)
        return []

    devices = []
    for xlsx_path in sorted(qq_data_dir.glob("*.xlsx")):
        rows = list(read_xlsx_rows(xlsx_path))
        if not rows:
            continue
        headers = [str(header).strip() for header in rows[0]]
        if "访客UA" in headers:
            ua_index = headers.index("访客UA")
        elif "User-Agent" in headers:
            ua_index = headers.index("User-Agent")
        else:
            continue
        for row in rows[1:]:
            if ua_index >= len(row):
                continue
            ua = str(row[ua_index]).strip()
            if ua and is_qq_user_agent(ua):
                devices.append(normalize_device_record({"userAgent": ua}, mode="qq"))
    return devices


def generate_unified_device_config_file(
    android_file: str | Path,
    iphone_file: str | Path,
    qq_data_dir: str | Path,
    output_file: str | Path,
) -> dict:
    android_data = load_encrypted_device_config(android_file)
    iphone_data = load_encrypted_device_config(iphone_file)
    qq_devices = load_qq_devices_from_xlsx(qq_data_dir)
    config = build_unified_device_config(android_data, iphone_data, qq_devices)
    write_encrypted_device_config(output_file, config)
    return config
