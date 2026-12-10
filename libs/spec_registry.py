"""机型规范库（specs/）的加载、跨字段不变量校验与 JSON Schema 校验。

计划书：docs/plans/2026-11-25-kunkun-device-spec-registry-plan.md
（§3.1 目录与单一真相、§3.2 机型记录、§3.3 多系统版本、§五 版本规范、§七 不变量表）。

本模块是 specs/ 的只读入口：不写盘、不联网、不 import GUI / 浏览器驱动，
也不引入第三方依赖（schema 校验是手写的 draft 2020-12 子集）。写入方（采集器、
编译器）负责产出；本模块负责「读得到、对得上」。

单一真相与文档路径（缺文件即视为「尚未采集」，不是默认值）：

    specs/schema/model.schema.json     机型规范记录   ← load_schema("model")
    specs/schema/shell.schema.json     壳（UA 文法）  ← load_schema("shell")
    specs/schema/version.schema.json   壳版本池       ← load_schema("version")
    specs/models/android.jsonl         一行一机型     ← load_models()
    specs/models/ios.jsonl
    specs/shells/*.json                壳规范         ← load_shells()
    specs/versions/*.json              版本池         ← load_versions()
    specs/os/sdk_map.json                              ← Registries.sdk_map
    specs/os/build_prefix_family.json                  ← Registries.build_prefix_family
    specs/os/min_sdk_matrix.json                       ← Registries.min_sdk_matrix
    specs/hardware/density_buckets.json                ← Registries.density_buckets
    specs/hardware/soc_gpu.json                        ← Registries.soc_gpu
    specs/models/sample.*.jsonl        测试夹具，默认不被 load_models() 加载

查表文件的最小形状（多写 meta 键不影响，取不到就是 None，对应检查跳过）：

    sdk_map.json                 {"15": 35, "16": 36}
    build_prefix_family.json     {"Xiaomi": {"15": ["A"], "16": ["B"]},
                                  "HUAWEI": {"13": ["H"], "14": ["H"]}}   # 值 = 合法前缀
    min_sdk_matrix.json          {"12": 106, "16": {"chrome_min": 130, "chrome_max": 149}}
                                  # 数字 = 旧形态（仅下限）；区间形态任一端可为 null，
                                  # null/缺省 = 未知，跳过对应方向的检查
    density_buckets.json         {"120": 0.75, "160": 1.0, "213": 1.33, "240": 1.5,
                                  "320": 2.0, "480": 3.0, "560": 3.5, "640": 4.0}
    soc_gpu.json                 {"Snapdragon 8 Gen 3": ["Adreno (TM) 750"],
                                  "Kirin 9000S": ["Maleoon 910"]}

validate_model() 覆盖计划书 §七 不变量表（一条规则一组 Issue code）：

    屏幕自洽        display.css_width_mismatch / display.css_height_mismatch
    DPR 合法        display.dpr_dpi_mismatch / display.dpr_not_in_bucket
    GPU 与 SoC      webgl.renderer_not_in_soc_gpu
    平板一致        display.tablet_tag_mismatch / display.tablet_diagonal_too_small /
                    display.phone_diagonal_too_large
    UA 与身份       ua.pixel_width_mismatch / ua.device_apple_mismatch
    版本联动        validate_version(): version.linkage_missing / version.duplicate_*
    桌面不混入      ua.desktop_in_mobile_pool
    系统版本合法    os.variant_out_of_support / os.sdk_unregistered / os.sdk_mismatch
    Build 与版本    os.build_prefix_mismatch
    Chrome 区间     ua.chrome_below_min_sdk / ua.chrome_above_max_sdk（缺 max 跳过上限）
    轮内一致        validate_round(): round.variant_inconsistent

取舍（改动前请先读）：

* 没有查表就不判：缺 soc_gpu.json 时不做 GPU 判定，缺 density_buckets.json 时
  不做密度桶判定——不拿代码里的常量冒充采集数据，也不静默补默认值；
  Registries.missing() 把缺了哪张表显式暴露出来。
* null = 未采集：display / soc / webgl 的 null 字段不做推断，只校验「已有的值
  是否自洽」。计划书 §3.2 的口径是「取不到就不编，缺字段的记录不进入需要该
  字段的任务」。
* S1b（鸿蒙 / 无型号 / 壳需求）：model.platform 支持 android / ios / harmonyos
  （鸿蒙记录保留 UA 原值，如 "12" / "6.1"，sdk_int / build.id / display 可为
  null）；identity.model 可为 null（无型号记录，用 identity.family 标识）——此时
  UA 的 Device/Apple 比对跳过，平台/系统版本一致性照常；壳用 requires 声明需要
  model / display / build，用 applies_chrome_matrix 声明是否套用系统 Chrome 区间
  （App 内嵌壳为 false，validate_ua(applies_chrome_matrix=…) 控制，默认 true；
  下限与上限同时受这个开关控制）。
* Issue 排序稳定：所有 validate_* 返回的列表按 (level 严重度, path, code, message)
  排序并去重，同一输入两次调用逐项相同；严重度顺序固定 error < warning < info。
* 不判 schema 之外的形状：validate_model() 只做语义不变量与必需字段，完整形状
  （额外字段、枚举、正则）由 validate_against_schema() 负责；两者都要跑，
  CI 才能同时挡住「形状错」和「字段互相矛盾」。
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

__all__ = [
    "CSS_PIXEL_TOLERANCE",
    "DENSITY_SCALE_MAX",
    "DENSITY_SCALE_MIN",
    "DPR_BUCKET_TOLERANCE",
    "DPR_DPI_TOLERANCE",
    "EVIDENCE_LEVELS",
    "LEVELS",
    "MODEL_FILE_NAMES",
    "MODEL_PLATFORMS",
    "PLATFORMS",
    "PRODUCTION_EVIDENCE_LEVELS",
    "RATIO_SUM_TOLERANCE",
    "REGISTRY_FILE_PATHS",
    "SCHEMA_FILE_NAMES",
    "SHELL_REQUIREMENTS",
    "SPECS_DIR_NAME",
    "TABLET_DIAGONAL_INCHES",
    "WEIGHT_SUM_TOLERANCE",
    "Issue",
    "Registries",
    "check_shell_requires",
    "default_specs_root",
    "issue_sort_key",
    "load_models",
    "load_registries",
    "load_schema",
    "load_shells",
    "load_versions",
    "read_jsonl",
    "schemas_dir",
    "validate_against_schema",
    "validate_model",
    "validate_round",
    "validate_shell",
    "validate_ua",
    "validate_version",
]

#: specs/ 目录名（相对仓库根）。
SPECS_DIR_NAME = "specs"

#: 生产机型库的规范文件名；sample.*.jsonl 是测试夹具，默认不加载（计划书 S1）。
MODEL_FILE_NAMES: tuple[str, ...] = ("android.jsonl", "ios.jsonl")

#: schema 名 -> 文件名（load_schema() 的入参）。
SCHEMA_FILE_NAMES: dict[str, str] = {
    "model": "model.schema.json",
    "shell": "shell.schema.json",
    "version": "version.schema.json",
}

#: 查表文件路径（相对 specs/），键名与 Registries 字段同名。
REGISTRY_FILE_PATHS: dict[str, tuple[str, ...]] = {
    "sdk_map": ("os", "sdk_map.json"),
    "build_prefix_family": ("os", "build_prefix_family.json"),
    "min_sdk_matrix": ("os", "min_sdk_matrix.json"),
    "density_buckets": ("hardware", "density_buckets.json"),
    "soc_gpu": ("hardware", "soc_gpu.json"),
}

#: 壳平台取值：壳只描述 Android / iOS 文法（鸿蒙机型复用 android 壳，映射由编译器负责）。
PLATFORMS: tuple[str, ...] = ("android", "ios")

#: 机型平台取值（计划书 §3.1 + 鸿蒙）。鸿蒙记录保留 UA 原值（如 "12" / "6.1"），
#: sdk_int / build.id / display 允许为 null，不按 Android 规则推断。
MODEL_PLATFORMS: tuple[str, ...] = ("android", "ios", "harmonyos")

#: 证据等级（计划书 §6.3，顺序即强弱）。
EVIDENCE_LEVELS: tuple[str, ...] = (
    "measured",
    "observed",
    "imported",
    "derived",
    "template",
    "conflict",
)

#: 可进生产池的证据等级；template / conflict 不可（计划书 §6.3）。
PRODUCTION_EVIDENCE_LEVELS: tuple[str, ...] = (
    "measured",
    "observed",
    "imported",
    "derived",
)

#: Issue 严重度顺序：error 在前。
LEVELS: tuple[str, ...] = ("error", "warning", "info")
_LEVEL_RANK: dict[str, int] = {level: index for index, level in enumerate(LEVELS)}

#: 屏幕自洽容差（物理像素）：|css.width × pixel_ratio − physical.width_px| ≤ 1。
CSS_PIXEL_TOLERANCE = 1.0

#: dpi/160 ≈ pixel_ratio 的容差（计划书 §七）。
DPR_DPI_TOLERANCE = 0.03

#: pixel_ratio 落在密度桶上的容差（分桶值本身有位小数，如 213dpi → 1.33125）。
DPR_BUCKET_TOLERANCE = 0.03

#: 平板判定对角线（英寸，计划书 §七）。
TABLET_DIAGONAL_INCHES = 7.0

#: GlobalDensityScale 的合理区间（OEM 显示缩放，不是密度比；超出只 warning）。
DENSITY_SCALE_MIN = 0.75
DENSITY_SCALE_MAX = 1.25

#: os.variants[].weight 求和容差。
WEIGHT_SUM_TOLERANCE = 1e-6

#: versions/*.json 的 ratio 求和容差。
RATIO_SUM_TOLERANCE = 1e-3

_MODEL_ID_RE = re.compile(
    r"^(?:android|ios|harmonyos):[a-z0-9][a-z0-9._-]*:[a-z0-9][a-z0-9._-]*$"
)
_SHELL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_TOKEN_SOURCE_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*$")
_PLACEHOLDER_RE = re.compile(r"\{([a-z0-9_]+)\}")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_HEX_RE = re.compile(r"^0x[0-9a-fA-F]{8}$")
_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)*$")
_LINKAGE_PATTERNS: dict[str, re.Pattern[str]] = {
    "xweb": re.compile(r"^[0-9]+$"),
    "mmwebsdk": re.compile(r"^[0-9]{8,12}$"),
    "build": re.compile(r"^[0-9]+$"),
    "chrome_version": re.compile(r"^[0-9]+(\.[0-9]+){1,3}$"),
}
_PIXEL_RE = re.compile(r"Pixel/([0-9]+)")
_APPLE_DEVICE_RE = re.compile(r"Device/Apple\(([^)]*)\)")
_CHROME_RE = re.compile(r"Chrome/([0-9]+)")
_ANDROID_RE = re.compile(r"Android ([0-9]+(?:\.[0-9]+)*)")
_IOS_OS_RE = re.compile(r"CPU (?:iPhone )?OS ([0-9]+(?:[_.][0-9]+)*)")
_DESKTOP_UA_RE = re.compile(
    r"Windows NT|Macintosh; Intel Mac OS X|X11; Linux (?:x86_64|i686|aarch64)"
)
_MOBILE_UA_RE = re.compile(r"Android|iPhone|iPad|iPod|Mobile/\w+")

_VERSION_PLATFORM_KEYS: tuple[str, ...] = ("android", "iphone", "ipad", "ios")
_REV_POLICIES: tuple[str, ...] = ("unique-per-device", "shared", "none")
_VERSIONS_APPS: tuple[str, ...] = ("wechat", "qq", "soul", "browser", "webview")
_SHELL_APPS: tuple[str, ...] = ("wechat", "qq", "soul", "browser", "safari", "webview")
_SHELL_INVARIANT_KINDS: tuple[str, ...] = (
    "equals",
    "table",
    "range",
    "regex",
    "prefix",
    "unique",
)
#: 版本联动是「整组切」：这些字段必须落在同一条 pool entry 里（计划书 §五 规则 2）。
_VERSION_LINKAGE: dict[tuple[str, str], tuple[str, ...]] = {
    ("wechat", "android"): ("hex", "xweb", "mmwebsdk"),
    ("wechat", "iphone"): ("hex",),
    ("wechat", "ipad"): ("hex",),
    ("wechat", "ios"): ("hex",),
    ("qq", "android"): ("build",),
}

_MAX_SCHEMA_DEPTH = 64


@dataclass(frozen=True, slots=True)
class Issue:
    """一条校验结论。

    level ∈ {"error", "warning", "info"}；path 用 JSONPath 风格
    （$.os.variants[1].weight）。排序键见 sort_key，与 issue_sort_key 一致：
    (严重度, path, code, message)。
    """

    level: str
    code: str
    path: str
    message: str

    def __post_init__(self) -> None:
        if self.level not in _LEVEL_RANK:
            raise ValueError(f"未知 Issue.level: {self.level!r}")
        if not self.code:
            raise ValueError("Issue.code 不能为空")
        if not self.path:
            raise ValueError("Issue.path 不能为空")

    @property
    def is_error(self) -> bool:
        """是否阻断（error）。"""
        return self.level == "error"

    @property
    def sort_key(self) -> tuple[int, str, str, str]:
        """稳定排序键：严重度优先，再按 path / code / message 字典序。"""
        return (_LEVEL_RANK[self.level], self.path, self.code, self.message)

    def to_dict(self) -> dict[str, str]:
        """转成可 JSON 序列化的 dict。"""
        return {
            "level": self.level,
            "code": self.code,
            "path": self.path,
            "message": self.message,
        }


def issue_sort_key(issue: Issue) -> tuple[int, str, str, str]:
    """Issue 的排序键（供外部 sorted(..., key=issue_sort_key) 复用）。"""
    return issue.sort_key


def _finalize(issues: Iterable[Issue]) -> list[Issue]:
    """按 sort_key 排序并去掉完全重复的条目，保证同一输入结果逐项相同。"""
    seen: set[tuple[int, str, str, str]] = set()
    result: list[Issue] = []
    for issue in sorted(issues, key=issue_sort_key):
        key = issue.sort_key
        if key in seen:
            continue
        seen.add(key)
        result.append(issue)
    return result


# ---------------------------------------------------------------------------
# 路径与文件读取
# ---------------------------------------------------------------------------


def default_specs_root() -> Path:
    """specs/ 根目录：默认仓库根下，KUNKUN_SPECS_ROOT 可覆盖（CI / 测试）。"""
    override = os.environ.get("KUNKUN_SPECS_ROOT", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(__file__).resolve().parents[1] / SPECS_DIR_NAME


def _specs_root(specs_root: str | Path | None = None) -> Path:
    if specs_root is None:
        return default_specs_root()
    return Path(specs_root).expanduser()


def schemas_dir(specs_root: str | Path | None = None) -> Path:
    """specs/schema/ 目录（schema 三件套所在）。"""
    return _specs_root(specs_root) / "schema"


def _read_json(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:  # pragma: no cover - 权限/磁盘异常
        raise ValueError(f"读取 JSON 失败: {path}: {exc}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 解析失败: {path}: {exc}") from exc


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    """读 JSONL：一行一条，空行忽略；解析失败带文件名与行号。"""
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:  # pragma: no cover - 权限/磁盘异常
        raise ValueError(f"读取 JSONL 失败: {target}: {exc}") from exc
    records: list[dict[str, Any]] = []
    for line_number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSONL 解析失败: {target}:{line_number}: {exc}") from exc
        if not isinstance(record, dict):
            raise TypeError(f"JSONL 行必须是 JSON 对象: {target}:{line_number}")
        records.append(record)
    return records


def load_schema(name: str, specs_root: str | Path | None = None) -> dict[str, Any]:
    """加载 schema：name 取 model / shell / version 或 schema 文件名。"""
    filename = SCHEMA_FILE_NAMES.get(name)
    if filename is None:
        if str(name).endswith(".json"):
            filename = str(name)
        else:
            raise ValueError(
                f"未知 schema: {name!r}（可选 {sorted(SCHEMA_FILE_NAMES)} 或 *.schema.json 文件名）"
            )
    path = schemas_dir(specs_root) / filename
    if not path.is_file():
        raise ValueError(f"schema 文件不存在: {path}")
    document = _read_json(path)
    if not isinstance(document, dict):
        raise TypeError(f"schema 必须是 JSON 对象: {path}")
    return document


def load_models(
    paths: str | Path | Sequence[str | Path] | None = None,
    *,
    specs_root: str | Path | None = None,
) -> list[dict[str, Any]]:
    """加载机型规范记录。

    默认只读 specs/models/android.jsonl 与 ios.jsonl（计划书 §3.1 的规范文件）；
    sample.*.jsonl 是 S1 的测试夹具，默认不加载，避免样例混进生产池。
    paths 可传单个路径或路径序列，按传入顺序读取（夹具测试就是这么用的）；
    文件不存在即跳过。
    """
    root = _specs_root(specs_root)
    if paths is None:
        targets = [root / "models" / name for name in MODEL_FILE_NAMES]
    elif isinstance(paths, (str, Path)):
        targets = [Path(paths).expanduser()]
    else:
        targets = [Path(path).expanduser() for path in paths]
    records: list[dict[str, Any]] = []
    for target in targets:
        if target.is_file():
            records.extend(read_jsonl(target))
    return records


def _load_json_dir(directory: Path) -> dict[str, Any]:
    if not directory.is_dir():
        return {}
    documents: dict[str, Any] = {}
    for path in sorted(directory.glob("*.json")):
        documents[path.stem] = _read_json(path)
    return documents


def load_shells(specs_root: str | Path | None = None) -> dict[str, Any]:
    """加载 specs/shells/*.json：返回 {文件名去后缀: 文档}，无目录返回空 dict。"""
    return _load_json_dir(_specs_root(specs_root) / "shells")


def load_versions(specs_root: str | Path | None = None) -> dict[str, Any]:
    """加载 specs/versions/*.json：返回 {文件名去后缀: 文档}，无目录返回空 dict。"""
    return _load_json_dir(_specs_root(specs_root) / "versions")


# ---------------------------------------------------------------------------
# 查表数据（计划书 §七 的判据来源）
# ---------------------------------------------------------------------------


def _wrapper(document: Any, key: str) -> Mapping[str, Any] | None:
    """兼容「裸表」与「{key: 表}」两种写法；都取不到就返回 None。"""
    if not isinstance(document, Mapping):
        return None
    inner = document.get(key)
    if isinstance(inner, Mapping):
        return inner
    return document


def _lookup_ci(table: Mapping[str, Any], key: str) -> Any:
    """大小写不敏感查表（厂商标识在库里大小写不一）。"""
    if key in table:
        return table[key]
    folded = key.strip().casefold()
    for candidate, value in table.items():
        if isinstance(candidate, str) and candidate.strip().casefold() == folded:
            return value
    return None


def _version_key(value: Any) -> tuple[int, ...] | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not _VERSION_RE.fullmatch(text):
        return None
    return tuple(int(part) for part in text.split("."))


def _compare_versions(left: tuple[int, ...], right: tuple[int, ...]) -> int:
    width = max(len(left), len(right))
    padded_left = left + (0,) * (width - len(left))
    padded_right = right + (0,) * (width - len(right))
    return (padded_left > padded_right) - (padded_left < padded_right)


def _lookup_version_value(table: Mapping[str, Any], version: Any) -> Any:
    """按完整版本号、再按大版本号查表（15.0 能命中 15）。"""
    if not isinstance(version, str):
        return None
    if version in table:
        return table[version]
    major = version.split(".", 1)[0]
    if major in table:
        return table[major]
    key = _version_key(version)
    if key is None:
        return None
    for candidate, value in table.items():
        if isinstance(candidate, str) and _version_key(candidate) == key:
            return value
    return None


def _sdk_table(document: Any) -> Mapping[str, Any] | None:
    if not isinstance(document, Mapping):
        return None
    for key in ("android", "versions", "sdk_map"):
        inner = document.get(key)
        if isinstance(inner, Mapping):
            return inner
    return document


def _dpr_value(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    if isinstance(value, Mapping):
        for key in ("dpr", "pixel_ratio", "ratio"):
            candidate = value.get(key)
            if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
                return float(candidate)
    return None


def _dpi_keys(dpi: float) -> tuple[str, ...]:
    text = f"{float(dpi):g}"
    keys = [text]
    if float(dpi).is_integer():
        keys.append(str(int(dpi)))
    return tuple(dict.fromkeys(keys))


@dataclass(frozen=True, slots=True)
class Registries:
    """计划书 §七 不变量依赖的查表数据。

    哪个文件不存在，对应字段就是 None，依赖它的检查直接跳过（不拿代码常量
    冒充采集数据）；missing() 把缺失项显式列出来，编译报告据此说明
    「哪些不变量本轮没有判定」。
    """

    sdk_map: Mapping[str, Any] | None = None
    build_prefix_family: Mapping[str, Any] | None = None
    min_sdk_matrix: Mapping[str, Any] | None = None
    density_buckets: Mapping[str, Any] | None = None
    soc_gpu: Mapping[str, Any] | None = None

    @classmethod
    def load(cls, specs_root: str | Path | None = None) -> Registries:
        """按 REGISTRY_FILE_PATHS 读 specs/；缺文件记 None。"""
        root = _specs_root(specs_root)
        loaded: dict[str, Any] = {}
        for name, parts in REGISTRY_FILE_PATHS.items():
            path = root.joinpath(*parts)
            loaded[name] = _read_json(path) if path.is_file() else None
        return cls(**loaded)

    def missing(self) -> tuple[str, ...]:
        """尚未提供的查表名（顺序同 REGISTRY_FILE_PATHS）。"""
        return tuple(
            name for name in REGISTRY_FILE_PATHS if getattr(self, name) is None
        )

    def sdk_for(self, version: Any) -> int | None:
        """系统版本 → SDK int；未登记返回 None（不猜）。"""
        table = _sdk_table(self.sdk_map)
        if table is None:
            return None
        value = _lookup_version_value(table, version)
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)) and math.isfinite(value):
            return int(value)
        return None

    def prefixes_for(self, manufacturer: Any, version: Any) -> tuple[str, ...] | None:
        """厂商 + 版本 → 合法 Build 前缀元组；厂商或版本未登记返回 None。"""
        table = _wrapper(self.build_prefix_family, "manufacturers")
        if (
            table is None
            or not isinstance(manufacturer, str)
            or not manufacturer.strip()
        ):
            return None
        per_vendor = _lookup_ci(table, manufacturer)
        if not isinstance(per_vendor, Mapping):
            return None
        prefixes = _lookup_version_value(per_vendor, version)
        if isinstance(prefixes, str):
            return (prefixes,)
        if isinstance(prefixes, (list, tuple)):
            items = tuple(
                str(item) for item in prefixes if isinstance(item, str) and item
            )
            return items or None
        return None

    def chrome_min_for(self, android_version: Any) -> int | None:
        """Android 版本 → 允许的最低 Chrome 主版本；未登记返回 None。"""
        table = _wrapper(self.min_sdk_matrix, "android")
        if table is None:
            return None
        value = _lookup_version_value(table, android_version)
        if isinstance(value, Mapping):
            for key in ("chrome_min", "min_chrome_major", "chrome_major"):
                candidate = value.get(key)
                if (
                    isinstance(candidate, (int, float))
                    and not isinstance(candidate, bool)
                    and math.isfinite(candidate)
                ):
                    return int(candidate)
            return None
        if isinstance(value, (list, tuple)) and value:
            value = value[0]
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        ):
            return int(value)
        return None

    def chrome_max_for(self, android_version: Any) -> int | None:
        """Android 版本 → 允许的最高 Chrome 主版本。

        只认区间形态 {chrome_min, chrome_max}；chrome_max 缺省/为 null 返回 None，
        调用方据此跳过上限检查（不编默认值）。数字形态没有上限，也返回 None。
        """
        table = _wrapper(self.min_sdk_matrix, "android")
        if table is None:
            return None
        value = _lookup_version_value(table, android_version)
        if not isinstance(value, Mapping):
            return None
        for key in ("chrome_max", "max_chrome_major", "chrome_max_major"):
            candidate = value.get(key)
            if (
                isinstance(candidate, (int, float))
                and not isinstance(candidate, bool)
                and math.isfinite(candidate)
            ):
                return int(candidate)
        return None

    def chrome_range_for(
        self, android_version: Any
    ) -> tuple[int | None, int | None] | None:
        """Android 版本 → (chrome_min, chrome_max)；版本未登记返回 None。

        兼容 min_sdk_matrix 的两种形态：

            "10": 92                                  # 旧形态：数字 = 下限，无上限
            "16": {"chrome_min": 130, "chrome_max": 149}  # 区间形态：任一端可为 null

        chrome_max 为 null/缺省表示上限未知，调用方跳过上限检查（不编默认值）。
        """
        table = _wrapper(self.min_sdk_matrix, "android")
        if table is None:
            return None
        if _lookup_version_value(table, android_version) is None:
            return None
        return (
            self.chrome_min_for(android_version),
            self.chrome_max_for(android_version),
        )

    def dpr_buckets(self) -> tuple[float, ...]:
        """密度桶对应的全部 DPR 值（升序去重）；无表返回空元组。"""
        table = _wrapper(self.density_buckets, "buckets")
        if table is None:
            return ()
        values = {_dpr_value(item) for item in table.values()}
        return tuple(sorted(value for value in values if value is not None))

    def dpr_for_dpi(self, dpi: Any) -> float | None:
        """密度 dpi → DPR；未登记返回 None（不按 dpi/160 猜）。"""
        table = _wrapper(self.density_buckets, "buckets")
        if table is None:
            return None
        if (
            isinstance(dpi, bool)
            or not isinstance(dpi, (int, float))
            or not math.isfinite(dpi)
        ):
            return None
        for key in _dpi_keys(dpi):
            value = table.get(key)
            number = _dpr_value(value)
            if number is not None:
                return number
        return None

    def gpus_for(self, chipset: Any) -> tuple[str, ...] | None:
        """SoC → 允许的 WebGL renderer 白名单；未登记返回 None。"""
        table = _wrapper(self.soc_gpu, "chipsets")
        if table is None or not isinstance(chipset, str) or not chipset.strip():
            return None
        value = _lookup_ci(table, chipset)
        if isinstance(value, Mapping):
            value = value.get("gpus") or value.get("renderers") or value.get("webgl")
        if isinstance(value, str):
            return (value,) if value else None
        if isinstance(value, (list, tuple)):
            items = tuple(str(item) for item in value if isinstance(item, str) and item)
            return items or None
        return None


def load_registries(specs_root: str | Path | None = None) -> Registries:
    """快捷入口：Registries.load(specs_root)。"""
    return Registries.load(specs_root)


# ---------------------------------------------------------------------------
# JSON Schema（draft 2020-12 子集）校验
# ---------------------------------------------------------------------------


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_integer(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value) and value.is_integer()


def _json_type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, Mapping):
        return "object"
    if isinstance(value, list):
        return "array"
    return type(value).__name__


def _type_matches(value: Any, expected: Any) -> bool:
    if isinstance(expected, list):
        return any(_type_matches(value, item) for item in expected)
    if expected == "object":
        return isinstance(value, Mapping)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return _is_integer(value)
    if expected == "number":
        return _is_number(value)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def _json_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left is right
    if _is_number(left) and _is_number(right):
        return float(left) == float(right)
    if isinstance(left, str) or isinstance(right, str):
        return isinstance(left, str) and isinstance(right, str) and left == right
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        if set(left) != set(right):
            return False
        return all(_json_equal(left[key], right[key]) for key in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _json_equal(item_left, item_right)
            for item_left, item_right in zip(left, right)
        )
    return False


def _canonical(value: Any) -> tuple[Any, ...]:
    """uniqueItems 用的可哈希规范形（bool 与数字区分，对象键排序）。"""
    if isinstance(value, bool):
        return ("boolean", value)
    if _is_number(value):
        return ("number", float(value))
    if isinstance(value, str):
        return ("string", value)
    if value is None:
        return ("null",)
    if isinstance(value, Mapping):
        return (
            "object",
            tuple(sorted((str(key), _canonical(item)) for key, item in value.items())),
        )
    if isinstance(value, list):
        return ("array", tuple(_canonical(item) for item in value))
    return ("other", repr(value))


def _parse_datetime(text: Any) -> datetime | None:
    if not isinstance(text, str):
        return None
    candidate = text.strip()
    if not candidate:
        return None
    if candidate.endswith(("Z", "z")):
        candidate = candidate[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(candidate)
    except ValueError:
        return None


def _resolve_ref(ref: Any, root: Mapping[str, Any]) -> Any:
    if not isinstance(ref, str) or not ref.startswith("#"):
        raise ValueError(f"只支持本地 $ref（#/...），实际 {ref!r}")
    fragment = ref[1:]
    if not fragment:
        return root
    if not fragment.startswith("/"):
        raise ValueError(f"$ref 片段非法：{ref!r}")
    node: Any = root
    for token in fragment.lstrip("/").split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, Mapping) or token not in node:
            raise ValueError(f"$ref 无法解析：{ref!r}")
        node = node[token]
    return node


def _join(path: str, key: str) -> str:
    return f"{path}.{key}"


def _index(path: str, index: int) -> str:
    return f"{path}[{index}]"


def validate_against_schema(
    document: Any, schema: Any, *, path: str = "$"
) -> list[Issue]:
    """用手写的 draft 2020-12 子集校验 JSON 文档。

    覆盖本仓 schema 实际用到的关键字：$ref（仅本地 #/...）、type、enum / const、
    pattern / minLength / maxLength、数值边界（minimum / maximum /
    exclusiveMinimum / exclusiveMaximum / multipleOf）、properties / required /
    additionalProperties / patternProperties / minProperties / maxProperties、
    items / prefixItems / minItems / maxItems / uniqueItems、
    allOf / anyOf / oneOf / not、format（date-time / date / uri）。
    未支持的关键字被忽略；外部 $ref 直接抛 ValueError（防拼错引用静默失效）。
    """
    if not isinstance(schema, Mapping):
        raise TypeError("schema 必须是 JSON 对象")
    issues: list[Issue] = []
    _validate_schema_node(
        document, schema, path=path, root=schema, issues=issues, depth=0
    )
    return _finalize(issues)


def _collect_schema_issues(
    value: Any,
    schema: Any,
    *,
    path: str,
    root: Mapping[str, Any],
    depth: int,
) -> list[Issue]:
    collected: list[Issue] = []
    _validate_schema_node(
        value, schema, path=path, root=root, issues=collected, depth=depth
    )
    return collected


def _validate_schema_node(
    value: Any,
    schema: Any,
    *,
    path: str,
    root: Mapping[str, Any],
    issues: list[Issue],
    depth: int,
) -> None:
    if depth > _MAX_SCHEMA_DEPTH:
        issues.append(
            Issue("error", "schema.too_deep", path, "schema 递归过深（疑似循环 $ref）")
        )
        return
    if schema is True:
        return
    if schema is False:
        issues.append(Issue("error", "schema.false", path, "该位置不允许任何值"))
        return
    if not isinstance(schema, Mapping):
        return

    ref = schema.get("$ref")
    if isinstance(ref, str):
        target = _resolve_ref(ref, root)
        _validate_schema_node(
            value, target, path=path, root=root, issues=issues, depth=depth + 1
        )

    expected = schema.get("type")
    if expected is not None and not _type_matches(value, expected):
        issues.append(
            Issue(
                "error",
                "schema.type",
                path,
                f"类型必须是 {expected}，实际 {_json_type_name(value)}",
            )
        )
        return

    if isinstance(schema.get("enum"), list):
        allowed = schema["enum"]
        if not any(_json_equal(value, item) for item in allowed):
            issues.append(
                Issue("error", "schema.enum", path, f"取值不在枚举内：{value!r}")
            )
    if "const" in schema and not _json_equal(value, schema["const"]):
        issues.append(
            Issue("error", "schema.const", path, f"必须等于常量 {schema['const']!r}")
        )

    if _is_number(value):
        _validate_numeric_schema(float(value), schema, path=path, issues=issues)
    if isinstance(value, str):
        _validate_string_schema(value, schema, path=path, issues=issues)
    if isinstance(value, Mapping):
        _validate_object_schema(
            value, schema, path=path, root=root, issues=issues, depth=depth
        )
    if isinstance(value, list):
        _validate_array_schema(
            value, schema, path=path, root=root, issues=issues, depth=depth
        )

    all_of = schema.get("allOf")
    if isinstance(all_of, list):
        for branch in all_of:
            _validate_schema_node(
                value, branch, path=path, root=root, issues=issues, depth=depth + 1
            )

    for keyword in ("anyOf", "oneOf"):
        branches = schema.get(keyword)
        if not isinstance(branches, list):
            continue
        results = [
            _collect_schema_issues(value, branch, path=path, root=root, depth=depth + 1)
            for branch in branches
        ]
        passing = [index for index, result in enumerate(results) if not result]
        if keyword == "anyOf" and not passing:
            issues.append(
                Issue(
                    "error",
                    "schema.anyOf",
                    path,
                    f"不满足 anyOf 的任一分支（共 {len(branches)} 个）",
                )
            )
        elif keyword == "oneOf":
            if not passing:
                issues.append(
                    Issue(
                        "error",
                        "schema.oneOf",
                        path,
                        f"不满足 oneOf 的任一分支（共 {len(branches)} 个）",
                    )
                )
            elif len(passing) > 1:
                issues.append(
                    Issue(
                        "error",
                        "schema.oneOf",
                        path,
                        f"匹配了 {len(passing)} 个 oneOf 分支，必须恰好 1 个",
                    )
                )

    if "not" in schema and not _collect_schema_issues(
        value, schema["not"], path=path, root=root, depth=depth + 1
    ):
        issues.append(Issue("error", "schema.not", path, "不允许匹配 not 分支"))


def _validate_numeric_schema(
    value: float, schema: Mapping[str, Any], *, path: str, issues: list[Issue]
) -> None:
    minimum = schema.get("minimum")
    if _is_number(minimum) and value < float(minimum):
        issues.append(
            Issue("error", "schema.minimum", path, f"{value:g} < minimum {minimum:g}")
        )
    maximum = schema.get("maximum")
    if _is_number(maximum) and value > float(maximum):
        issues.append(
            Issue("error", "schema.maximum", path, f"{value:g} > maximum {maximum:g}")
        )
    exclusive_minimum = schema.get("exclusiveMinimum")
    if _is_number(exclusive_minimum) and value <= float(exclusive_minimum):
        issues.append(
            Issue(
                "error",
                "schema.exclusive_minimum",
                path,
                f"{value:g} <= exclusiveMinimum {exclusive_minimum:g}",
            )
        )
    exclusive_maximum = schema.get("exclusiveMaximum")
    if _is_number(exclusive_maximum) and value >= float(exclusive_maximum):
        issues.append(
            Issue(
                "error",
                "schema.exclusive_maximum",
                path,
                f"{value:g} >= exclusiveMaximum {exclusive_maximum:g}",
            )
        )
    multiple_of = schema.get("multipleOf")
    if _is_number(multiple_of) and float(multiple_of) > 0:
        quotient = value / float(multiple_of)
        if abs(quotient - round(quotient)) > 1e-9:
            issues.append(
                Issue(
                    "error",
                    "schema.multiple_of",
                    path,
                    f"{value:g} 不是 {multiple_of:g} 的整数倍",
                )
            )


def _validate_string_schema(
    value: str, schema: Mapping[str, Any], *, path: str, issues: list[Issue]
) -> None:
    min_length = schema.get("minLength")
    if (
        isinstance(min_length, int)
        and not isinstance(min_length, bool)
        and len(value) < min_length
    ):
        issues.append(
            Issue(
                "error",
                "schema.min_length",
                path,
                f"长度 {len(value)} < minLength {min_length}",
            )
        )
    max_length = schema.get("maxLength")
    if (
        isinstance(max_length, int)
        and not isinstance(max_length, bool)
        and len(value) > max_length
    ):
        issues.append(
            Issue(
                "error",
                "schema.max_length",
                path,
                f"长度 {len(value)} > maxLength {max_length}",
            )
        )
    pattern = schema.get("pattern")
    if isinstance(pattern, str):
        try:
            matched = re.search(pattern, value)
        except re.error as exc:  # pragma: no cover - schema 自身写错
            issues.append(
                Issue("error", "schema.pattern", path, f"pattern 非法：{exc}")
            )
            matched = True
        if matched is None:
            issues.append(
                Issue(
                    "error",
                    "schema.pattern",
                    path,
                    f"取值不匹配 {pattern!r}：{value!r}",
                )
            )
    fmt = schema.get("format")
    if isinstance(fmt, str):
        _validate_format(value, fmt, path=path, issues=issues)


def _validate_format(value: str, fmt: str, *, path: str, issues: list[Issue]) -> None:
    if fmt == "date-time":
        if _parse_datetime(value) is None:
            issues.append(
                Issue(
                    "error", "schema.format", path, f"不是合法的 date-time：{value!r}"
                )
            )
    elif fmt == "date":
        try:
            date.fromisoformat(value)
        except ValueError:
            issues.append(
                Issue("error", "schema.format", path, f"不是合法的 date：{value!r}")
            )
    elif fmt == "uri" and not urlsplit(value).scheme:
        issues.append(
            Issue("error", "schema.format", path, f"不是合法的 uri：{value!r}")
        )


def _validate_object_schema(
    value: Mapping[str, Any],
    schema: Mapping[str, Any],
    *,
    path: str,
    root: Mapping[str, Any],
    issues: list[Issue],
    depth: int,
) -> None:
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        properties = {}
    required = schema.get("required")
    if isinstance(required, list):
        for key in required:
            if isinstance(key, str) and key not in value:
                issues.append(
                    Issue(
                        "error",
                        "schema.required",
                        _join(path, key),
                        f"缺少必需字段 {key}",
                    )
                )
    for key, sub_schema in properties.items():
        if key in value:
            _validate_schema_node(
                value[key],
                sub_schema,
                path=_join(path, str(key)),
                root=root,
                issues=issues,
                depth=depth + 1,
            )
    pattern_properties = schema.get("patternProperties")
    additional = schema.get("additionalProperties")
    known = set(properties)
    for key, item in value.items():
        if key in known:
            continue
        matched_pattern = False
        if isinstance(pattern_properties, Mapping):
            for pattern, sub_schema in pattern_properties.items():
                if isinstance(pattern, str) and re.search(pattern, str(key)):
                    matched_pattern = True
                    _validate_schema_node(
                        item,
                        sub_schema,
                        path=_join(path, str(key)),
                        root=root,
                        issues=issues,
                        depth=depth + 1,
                    )
        if matched_pattern:
            continue
        if additional is False:
            issues.append(
                Issue(
                    "error",
                    "schema.additional_properties",
                    _join(path, str(key)),
                    f"不允许的额外字段 {key}",
                )
            )
        elif isinstance(additional, Mapping):
            _validate_schema_node(
                item,
                additional,
                path=_join(path, str(key)),
                root=root,
                issues=issues,
                depth=depth + 1,
            )
    min_properties = schema.get("minProperties")
    if (
        isinstance(min_properties, int)
        and not isinstance(min_properties, bool)
        and len(value) < min_properties
    ):
        issues.append(
            Issue(
                "error",
                "schema.min_properties",
                path,
                f"字段数 {len(value)} < {min_properties}",
            )
        )
    max_properties = schema.get("maxProperties")
    if (
        isinstance(max_properties, int)
        and not isinstance(max_properties, bool)
        and len(value) > max_properties
    ):
        issues.append(
            Issue(
                "error",
                "schema.max_properties",
                path,
                f"字段数 {len(value)} > {max_properties}",
            )
        )


def _validate_array_schema(
    value: list[Any],
    schema: Mapping[str, Any],
    *,
    path: str,
    root: Mapping[str, Any],
    issues: list[Issue],
    depth: int,
) -> None:
    items = schema.get("items")
    if items is False and value:
        issues.append(Issue("error", "schema.items", path, "该数组不允许出现元素"))
    elif isinstance(items, Mapping):
        for index, item in enumerate(value):
            _validate_schema_node(
                item,
                items,
                path=_index(path, index),
                root=root,
                issues=issues,
                depth=depth + 1,
            )
    prefix_items = schema.get("prefixItems")
    if isinstance(prefix_items, list):
        for index, sub_schema in enumerate(prefix_items):
            if index < len(value):
                _validate_schema_node(
                    value[index],
                    sub_schema,
                    path=_index(path, index),
                    root=root,
                    issues=issues,
                    depth=depth + 1,
                )
    min_items = schema.get("minItems")
    if (
        isinstance(min_items, int)
        and not isinstance(min_items, bool)
        and len(value) < min_items
    ):
        issues.append(
            Issue(
                "error",
                "schema.min_items",
                path,
                f"元素数 {len(value)} < minItems {min_items}",
            )
        )
    max_items = schema.get("maxItems")
    if (
        isinstance(max_items, int)
        and not isinstance(max_items, bool)
        and len(value) > max_items
    ):
        issues.append(
            Issue(
                "error",
                "schema.max_items",
                path,
                f"元素数 {len(value)} > maxItems {max_items}",
            )
        )
    if schema.get("uniqueItems") is True:
        seen: dict[tuple[Any, ...], int] = {}
        for index, item in enumerate(value):
            key = _canonical(item)
            if key in seen:
                issues.append(
                    Issue(
                        "error",
                        "schema.unique_items",
                        _index(path, index),
                        f"与第 {seen[key]} 项重复",
                    )
                )
            else:
                seen[key] = index


# ---------------------------------------------------------------------------
# 机型记录不变量（计划书 §七）
# ---------------------------------------------------------------------------


def validate_model(
    model: Any,
    *,
    registries: Registries | None = None,
    ua_samples: Iterable[str] = (),
    path: str = "$",
    applies_chrome_matrix: bool = True,
) -> list[Issue]:
    """校验一条机型规范记录（计划书 §七 表内不变量）。

    registries 传 Registries.load() 的结果才会执行需要查表的判定（DPR 密度桶、
    SoC↔GPU、Build 前缀族、Chrome 下限）；缺表即跳过，不猜。ua_samples 传按该
    机型合成的 UA 串，额外校验「UA 与身份一致」「桌面不混入」与「Chrome 下限」。
    返回列表已按 issue_sort_key 排序去重。
    """
    issues: list[Issue] = []
    if not isinstance(model, Mapping):
        return [Issue("error", "model.not_object", path, "机型记录必须是 JSON 对象")]

    def add(level: str, code: str, sub_path: str, message: str) -> None:
        issues.append(Issue(level, code, sub_path, message))

    for key in (
        "id",
        "platform",
        "identity",
        "os",
        "display",
        "soc",
        "webgl",
        "evidence",
        "sources",
    ):
        if key not in model:
            add("error", "model.missing_field", _join(path, key), f"缺少必需字段 {key}")

    platform = model.get("platform")
    if platform not in MODEL_PLATFORMS:
        add(
            "error",
            "model.invalid_platform",
            _join(path, "platform"),
            f"platform 必须是 {' / '.join(MODEL_PLATFORMS)}，实际 {platform!r}",
        )

    model_id = model.get("id")
    if not isinstance(model_id, str) or not _MODEL_ID_RE.fullmatch(model_id):
        add(
            "error",
            "id.invalid_format",
            _join(path, "id"),
            "id 必须是 <platform>:<manufacturer>:<model>，全小写、不含空格",
        )
    elif (
        isinstance(platform, str)
        and platform in MODEL_PLATFORMS
        and model_id.split(":", 1)[0] != platform
    ):
        add(
            "error",
            "id.platform_mismatch",
            _join(path, "id"),
            f"id 前缀与 platform {platform!r} 不一致：{model_id!r}",
        )

    manufacturer: str | None = None
    identity = model.get("identity")
    if not isinstance(identity, Mapping):
        add(
            "error",
            "identity.not_object",
            _join(path, "identity"),
            "identity 必须是 JSON 对象",
        )
    else:
        for key in (
            "manufacturer",
            "brand",
            "model",
            "marketname",
            "device",
            "product",
        ):
            if key not in identity:
                add(
                    "error",
                    "identity.missing_field",
                    _join(_join(path, "identity"), key),
                    f"缺少 {key}",
                )
        # 厂商/品牌是分组键，必须存在；model 允许为 null（无型号记录，如
        # identity.family = iphone-generic），不是 error——是否可用于某个壳
        # 由壳的 requires 声明在合成前判定。
        for key in ("manufacturer", "brand"):
            value = identity.get(key)
            if not isinstance(value, str) or not value.strip():
                add(
                    "error",
                    "identity.missing_value",
                    _join(_join(path, "identity"), key),
                    f"{key} 必须是非空字符串",
                )
        model_value = identity.get("model")
        if model_value is not None and (
            not isinstance(model_value, str) or not model_value.strip()
        ):
            add(
                "error",
                "identity.invalid_model",
                _join(_join(path, "identity"), "model"),
                "model 必须是字符串或 null（无型号记录用 null + family 标识）",
            )
        family_value = identity.get("family")
        if family_value is not None and (
            not isinstance(family_value, str) or not family_value.strip()
        ):
            add(
                "error",
                "identity.invalid_family",
                _join(_join(path, "identity"), "family"),
                "family 必须是字符串或 null",
            )
        for key in ("marketname", "device", "product"):
            value = identity.get(key)
            if value is not None and not isinstance(value, str):
                add(
                    "error",
                    "identity.invalid_value",
                    _join(_join(path, "identity"), key),
                    f"{key} 必须是字符串或 null",
                )
        raw_manufacturer = identity.get("manufacturer")
        manufacturer = (
            raw_manufacturer.strip() if isinstance(raw_manufacturer, str) else None
        )

    # ----- os.variants：系统版本合法 / Build 前缀按厂商分族 -----
    os_object = model.get("os")
    if not isinstance(os_object, Mapping):
        add("error", "os.not_object", _join(path, "os"), "os 必须是 JSON 对象")
    else:
        support = os_object.get("support")
        min_key: tuple[int, ...] | None = None
        max_key: tuple[int, ...] | None = None
        if not isinstance(support, Mapping):
            add(
                "error",
                "os.support_not_object",
                _join(path, "os.support"),
                "support 必须是 JSON 对象",
            )
        else:
            for key in ("min_version", "max_version"):
                if key not in support:
                    add(
                        "error",
                        "os.support_missing_field",
                        _join(_join(path, "os.support"), key),
                        f"缺少 {key}",
                    )
            min_key = _version_key(support.get("min_version"))
            max_key = _version_key(support.get("max_version"))
            for key in ("min_version", "max_version"):
                value = support.get(key)
                if value is not None and _version_key(value) is None:
                    add(
                        "error",
                        "os.support_version_invalid",
                        _join(_join(path, "os.support"), key),
                        f"{key} 必须是点分数字或 null：{value!r}",
                    )

        variants = os_object.get("variants")
        if not isinstance(variants, list) or not variants:
            add(
                "error",
                "os.variants_empty",
                _join(path, "os.variants"),
                "variants 必须是非空数组",
            )
            variants = []
        seen_versions: dict[str, int] = {}
        for index, variant in enumerate(variants):
            variant_path = _index(_join(path, "os.variants"), index)
            if not isinstance(variant, Mapping):
                add(
                    "error",
                    "os.variant_not_object",
                    variant_path,
                    "变体必须是 JSON 对象",
                )
                continue
            version = variant.get("version")
            version_key = _version_key(version)
            if version_key is None:
                add(
                    "error",
                    "os.variant_version_invalid",
                    _join(variant_path, "version"),
                    f"version 必须是点分数字：{version!r}",
                )
            else:
                assert isinstance(version, str)
                if version in seen_versions:
                    add(
                        "error",
                        "os.variant_duplicate",
                        _join(variant_path, "version"),
                        f"版本 {version} 与 variants[{seen_versions[version]}] 重复",
                    )
                else:
                    seen_versions[version] = index
                if min_key is not None and _compare_versions(version_key, min_key) < 0:
                    add(
                        "error",
                        "os.variant_out_of_support",
                        _join(variant_path, "version"),
                        f"版本 {version} 低于 support.min_version",
                    )
                if max_key is not None and _compare_versions(version_key, max_key) > 0:
                    add(
                        "error",
                        "os.variant_out_of_support",
                        _join(variant_path, "version"),
                        f"版本 {version} 高于 support.max_version",
                    )

            weight = variant.get("weight")
            if not _is_number(weight) or weight <= 0 or weight > 1:
                add(
                    "error",
                    "os.variant_weight_invalid",
                    _join(variant_path, "weight"),
                    f"weight 必须在 (0, 1]：{weight!r}",
                )

            sdk_int = variant.get("sdk_int")
            if sdk_int is not None:
                if not _is_integer(sdk_int) or int(sdk_int) < 1:
                    add(
                        "error",
                        "os.sdk_invalid",
                        _join(variant_path, "sdk_int"),
                        f"sdk_int 必须是正整数或 null：{sdk_int!r}",
                    )
                elif (
                    platform == "android"
                    and registries is not None
                    and registries.sdk_map is not None
                    and version_key is not None
                ):
                    # 表不存在 = 尚未采集，跳过；表存在但版本未登记才是 error。
                    mapped = registries.sdk_for(version)
                    if mapped is None:
                        add(
                            "error",
                            "os.sdk_unregistered",
                            _join(variant_path, "sdk_int"),
                            f"sdk_map 未登记 Android {version}，该变体不能参与合成",
                        )
                    elif int(sdk_int) != mapped:
                        add(
                            "error",
                            "os.sdk_mismatch",
                            _join(variant_path, "sdk_int"),
                            f"sdk_int={int(sdk_int)} 与 sdk_map[{version}]={mapped} 不一致",
                        )

            build = variant.get("build")
            if not isinstance(build, Mapping):
                add(
                    "error",
                    "os.build_not_object",
                    _join(variant_path, "build"),
                    "build 必须是 JSON 对象",
                )
            else:
                build_id = build.get("id")
                if build_id is not None and not isinstance(build_id, str):
                    add(
                        "error",
                        "os.build_id_invalid",
                        _join(_join(variant_path, "build"), "id"),
                        "build.id 必须是字符串或 null",
                    )
                elif (
                    isinstance(build_id, str)
                    and build_id.strip()
                    and registries is not None
                    and version_key is not None
                ):
                    prefixes = registries.prefixes_for(manufacturer, version)
                    if prefixes is not None and not any(
                        build_id.startswith(prefix) for prefix in prefixes
                    ):
                        add(
                            "error",
                            "os.build_prefix_mismatch",
                            _join(_join(variant_path, "build"), "id"),
                            f"Build {build_id!r} 不属于 {manufacturer!r} 在 Android {version} 的"
                            f" 前缀族 {list(prefixes)}",
                        )

            variant_evidence = variant.get("evidence")
            if variant_evidence is not None and variant_evidence not in EVIDENCE_LEVELS:
                add(
                    "error",
                    "os.variant_evidence_invalid",
                    _join(variant_path, "evidence"),
                    f"evidence 必须是 {list(EVIDENCE_LEVELS)} 之一或 null",
                )

        weights = [
            float(variant["weight"])
            for variant in variants
            if isinstance(variant, Mapping) and _is_number(variant.get("weight"))
        ]
        if weights and abs(sum(weights) - 1.0) > WEIGHT_SUM_TOLERANCE:
            add(
                "error",
                "os.variant_weight_sum",
                _join(path, "os.variants"),
                f"variant 权重合计 {sum(weights):.6f} ≠ 1",
            )

    # ----- display：屏幕自洽 / DPR 合法 / 平板一致 -----
    display = model.get("display")
    physical: Mapping[str, Any] | None = None
    css: Mapping[str, Any] | None = None
    width_px: int | None = None
    height_px: int | None = None
    density_dpi: float | None = None
    css_width: float | None = None
    css_height: float | None = None
    pixel_ratio: float | None = None
    if not isinstance(display, Mapping):
        add(
            "error",
            "display.not_object",
            _join(path, "display"),
            "display 必须是 JSON 对象",
        )
    else:
        for key in ("physical", "css", "form_factor", "vendor_overrides"):
            if key not in display:
                add(
                    "error",
                    "display.missing_field",
                    _join(_join(path, "display"), key),
                    f"缺少 {key}",
                )
        raw_physical = display.get("physical")
        raw_css = display.get("css")
        physical = raw_physical if isinstance(raw_physical, Mapping) else None
        css = raw_css if isinstance(raw_css, Mapping) else None
        if physical is None:
            add(
                "error",
                "display.physical_not_object",
                _join(path, "display.physical"),
                "physical 必须是 JSON 对象",
            )
        else:
            for key in ("width_px", "height_px", "density_dpi"):
                if key not in physical:
                    add(
                        "error",
                        "display.physical_missing_field",
                        _join(_join(path, "display.physical"), key),
                        f"缺少 {key}",
                    )
                value = physical.get(key)
                if value is not None and not _is_number(value):
                    add(
                        "error",
                        "display.physical_invalid",
                        _join(_join(path, "display.physical"), key),
                        f"{key} 必须是数字或 null",
                    )
            width_px = _optional_int(physical.get("width_px"))
            height_px = _optional_int(physical.get("height_px"))
            density_dpi = _optional_number(physical.get("density_dpi"))
            if width_px is not None and width_px <= 0:
                add(
                    "error",
                    "display.physical_invalid",
                    _join(path, "display.physical.width_px"),
                    "width_px 必须 > 0",
                )
            if height_px is not None and height_px <= 0:
                add(
                    "error",
                    "display.physical_invalid",
                    _join(path, "display.physical.height_px"),
                    "height_px 必须 > 0",
                )
            if density_dpi is not None and density_dpi <= 0:
                add(
                    "error",
                    "display.physical_invalid",
                    _join(path, "display.physical.density_dpi"),
                    "density_dpi 必须 > 0",
                )
        if css is None:
            add(
                "error",
                "display.css_not_object",
                _join(path, "display.css"),
                "css 必须是 JSON 对象",
            )
        else:
            for key in ("width", "height", "pixel_ratio"):
                if key not in css:
                    add(
                        "error",
                        "display.css_missing_field",
                        _join(_join(path, "display.css"), key),
                        f"缺少 {key}",
                    )
                value = css.get(key)
                if value is not None and not _is_number(value):
                    add(
                        "error",
                        "display.css_invalid",
                        _join(_join(path, "display.css"), key),
                        f"{key} 必须是数字或 null",
                    )
            css_width = _optional_number(css.get("width"))
            css_height = _optional_number(css.get("height"))
            pixel_ratio = _optional_number(css.get("pixel_ratio"))
            for key, value in (
                ("width", css_width),
                ("height", css_height),
                ("pixel_ratio", pixel_ratio),
            ):
                if value is not None and value < 0:
                    add(
                        "error",
                        "display.css_invalid",
                        _join(_join(path, "display.css"), key),
                        f"{key} 不能为负",
                    )

        if (
            css_width is not None
            and pixel_ratio is not None
            and width_px is not None
            and abs(css_width * pixel_ratio - width_px) > CSS_PIXEL_TOLERANCE
        ):
            add(
                "error",
                "display.css_width_mismatch",
                _join(path, "display.css"),
                f"css.width×pixel_ratio={css_width * pixel_ratio:g} 与 "
                f"physical.width_px={width_px} 相差超过 {CSS_PIXEL_TOLERANCE:g}",
            )
        if (
            css_height is not None
            and pixel_ratio is not None
            and height_px is not None
            and abs(css_height * pixel_ratio - height_px) > CSS_PIXEL_TOLERANCE
        ):
            add(
                "error",
                "display.css_height_mismatch",
                _join(path, "display.css"),
                f"css.height×pixel_ratio={css_height * pixel_ratio:g} 与 "
                f"physical.height_px={height_px} 相差超过 {CSS_PIXEL_TOLERANCE:g}",
            )

        if pixel_ratio is not None:
            if platform == "android" and density_dpi is not None:
                expected_ratio = density_dpi / 160.0
                if abs(expected_ratio - pixel_ratio) > DPR_DPI_TOLERANCE:
                    add(
                        "error",
                        "display.dpr_dpi_mismatch",
                        _join(path, "display.css.pixel_ratio"),
                        f"dpi/160={expected_ratio:g} 与 pixel_ratio={pixel_ratio:g} 相差超过"
                        f" {DPR_DPI_TOLERANCE:g}",
                    )
            if platform == "android" and registries is not None:
                buckets = registries.dpr_buckets()
                if buckets and not any(
                    abs(bucket - pixel_ratio) <= DPR_BUCKET_TOLERANCE
                    for bucket in buckets
                ):
                    add(
                        "error",
                        "display.dpr_not_in_bucket",
                        _join(path, "display.css.pixel_ratio"),
                        f"pixel_ratio={pixel_ratio:g} 不在密度桶 {list(buckets)} 内"
                        f"（容差 {DPR_BUCKET_TOLERANCE:g}）",
                    )

        vendor_overrides = display.get("vendor_overrides")
        if vendor_overrides is not None:
            if not isinstance(vendor_overrides, Mapping):
                add(
                    "error",
                    "display.vendor_overrides_not_object",
                    _join(path, "display.vendor_overrides"),
                    "vendor_overrides 必须是 JSON 对象",
                )
            else:
                for key in ("status_bar_px", "density_scale"):
                    if key not in vendor_overrides:
                        add(
                            "error",
                            "display.vendor_overrides_missing_field",
                            _join(_join(path, "display.vendor_overrides"), key),
                            f"缺少 {key}",
                        )
                observed_fields = {
                    "status_bar_px": "integer",
                    "density_scale": "number",
                    "font_scale": "number",
                }
                for key, kind in observed_fields.items():
                    value = vendor_overrides.get(key)
                    if value is None:
                        continue
                    if kind == "integer" and (not _is_integer(value) or int(value) < 0):
                        add(
                            "error",
                            "display.vendor_overrides_invalid",
                            _join(_join(path, "display.vendor_overrides"), key),
                            f"{key} 必须是 ≥0 的整数或 null",
                        )
                    elif kind == "number" and (
                        not _is_number(value) or float(value) < 0
                    ):
                        add(
                            "error",
                            "display.vendor_overrides_invalid",
                            _join(_join(path, "display.vendor_overrides"), key),
                            f"{key} 必须是 ≥0 的数字或 null",
                        )
                density_scale = vendor_overrides.get("density_scale")
                if _is_number(density_scale) and not (
                    DENSITY_SCALE_MIN <= float(density_scale) <= DENSITY_SCALE_MAX
                ):
                    add(
                        "warning",
                        "display.density_scale_out_of_range",
                        _join(_join(path, "display.vendor_overrides"), "density_scale"),
                        f"density_scale={density_scale} 超出合理区间 "
                        f"{DENSITY_SCALE_MIN:g}–{DENSITY_SCALE_MAX:g}"
                        "（OEM 显示缩放，不是密度比；只告警，不与 dpi 交叉）",
                    )

        form_factor = display.get("form_factor")
        if form_factor not in ("phone", "tablet", "foldable", None):
            add(
                "error",
                "display.invalid_form_factor",
                _join(path, "display.form_factor"),
                "form_factor 必须是 phone / tablet / foldable / null",
            )
        tags = model.get("tags")
        tag_names = tags if isinstance(tags, list) else []
        has_tablet_tag = any(
            isinstance(tag, str) and tag.casefold() == "tablet" for tag in tag_names
        )
        if form_factor is not None:
            if (form_factor == "tablet") != has_tablet_tag:
                add(
                    "error",
                    "display.tablet_tag_mismatch",
                    _join(path, "display.form_factor"),
                    f"form_factor={form_factor!r} 与 tags 的 tablet 标记不一致"
                    f"（tags={tag_names!r}）",
                )
        elif has_tablet_tag:
            add(
                "warning",
                "display.form_factor_missing",
                _join(path, "display.form_factor"),
                "tags 标了 tablet 但 form_factor 为 null，无法判定平板一致",
            )
        if (
            form_factor in ("phone", "tablet")
            and width_px
            and height_px
            and density_dpi
        ):
            diagonal = math.hypot(width_px, height_px) / density_dpi
            if form_factor == "tablet" and diagonal < TABLET_DIAGONAL_INCHES:
                add(
                    "error",
                    "display.tablet_diagonal_too_small",
                    _join(path, "display"),
                    f"对角线 {diagonal:.2f} 英寸 < {TABLET_DIAGONAL_INCHES:g}，不能标 tablet",
                )
            if form_factor == "phone" and diagonal >= TABLET_DIAGONAL_INCHES:
                add(
                    "error",
                    "display.phone_diagonal_too_large",
                    _join(path, "display"),
                    f"对角线 {diagonal:.2f} 英寸 ≥ {TABLET_DIAGONAL_INCHES:g}，不能标 phone",
                )

    # ----- soc / webgl：GPU 与 SoC 一致 -----
    soc = model.get("soc")
    webgl = model.get("webgl")
    chipset: Any = None
    renderer: Any = None
    if not isinstance(soc, Mapping):
        add("error", "soc.not_object", _join(path, "soc"), "soc 必须是 JSON 对象")
    else:
        for key in ("chipset", "model", "gpu", "gpu_vendor"):
            if key not in soc:
                add(
                    "error",
                    "soc.missing_field",
                    _join(_join(path, "soc"), key),
                    f"缺少 {key}",
                )
        chipset = soc.get("chipset")
    if not isinstance(webgl, Mapping):
        add("error", "webgl.not_object", _join(path, "webgl"), "webgl 必须是 JSON 对象")
    else:
        for key in ("renderer", "vendor", "angle_renderer", "max_texture_size"):
            if key not in webgl:
                add(
                    "error",
                    "webgl.missing_field",
                    _join(_join(path, "webgl"), key),
                    f"缺少 {key}",
                )
        renderer = webgl.get("renderer")
    if registries is not None and isinstance(chipset, str) and chipset.strip():
        allowed_renderers = registries.gpus_for(chipset)
        if (
            allowed_renderers is not None
            and isinstance(renderer, str)
            and renderer
            and renderer not in allowed_renderers
        ):
            add(
                "error",
                "webgl.renderer_not_in_soc_gpu",
                _join(path, "webgl.renderer"),
                f"renderer={renderer!r} 不在 soc_gpu[{chipset!r}]={list(allowed_renderers)} 内",
            )

    # ----- evidence / sources：证据等级与来源 -----
    evidence = model.get("evidence")
    level: Any = None
    if not isinstance(evidence, Mapping):
        add(
            "error",
            "evidence.not_object",
            _join(path, "evidence"),
            "evidence 必须是 JSON 对象",
        )
    else:
        level = evidence.get("level")
        if level not in EVIDENCE_LEVELS:
            add(
                "error",
                "evidence.invalid_level",
                _join(path, "evidence.level"),
                f"evidence.level 必须是 {list(EVIDENCE_LEVELS)} 之一",
            )
        elif level == "template":
            add(
                "warning",
                "evidence.template_not_production",
                _join(path, "evidence.level"),
                "template 级证据不可进生产池（计划书 §6.3）",
            )
        elif level == "conflict":
            add(
                "warning",
                "evidence.conflict_pending",
                _join(path, "evidence.level"),
                "conflict 级证据不可进池，须进人工队列",
            )
        fields = evidence.get("fields")
        if not isinstance(fields, list) or any(
            not isinstance(field, str) for field in fields
        ):
            add(
                "error",
                "evidence.fields_invalid",
                _join(path, "evidence.fields"),
                "fields 必须是字符串数组",
            )

    sources = model.get("sources")
    if not isinstance(sources, list) or not sources:
        add(
            "error",
            "evidence.sources_missing",
            _join(path, "sources"),
            "sources 必须是非空数组",
        )
    else:
        for index, source in enumerate(sources):
            source_path = _index(_join(path, "sources"), index)
            if not isinstance(source, Mapping):
                add(
                    "error", "source.not_object", source_path, "source 必须是 JSON 对象"
                )
                continue
            name = source.get("source")
            if not isinstance(name, str) or not name.strip():
                add(
                    "error",
                    "source.name_missing",
                    _join(source_path, "source"),
                    "source.source 必须是非空字符串",
                )
            sha256 = source.get("sha256")
            if sha256 is not None and (
                not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256)
            ):
                add(
                    "error",
                    "source.sha256_invalid",
                    _join(source_path, "sha256"),
                    "sha256 必须是 64 位小写十六进制或 null",
                )
            fetched_at = source.get("fetched_at")
            if fetched_at is not None and _parse_datetime(fetched_at) is None:
                add(
                    "error",
                    "source.fetched_at_invalid",
                    _join(source_path, "fetched_at"),
                    f"fetched_at 必须是 ISO8601 date-time 或 null：{fetched_at!r}",
                )
        if level == "measured":
            has_sha = any(
                isinstance(source, Mapping) and isinstance(source.get("sha256"), str)
                for source in sources
            )
            if not has_sha:
                add(
                    "error",
                    "evidence.measured_without_sha",
                    _join(path, "sources"),
                    "measured 级证据至少需要一个带 sha256 的来源",
                )

    for index, ua in enumerate(ua_samples):
        if not isinstance(ua, str) or not ua.strip():
            add(
                "error",
                "ua.not_string",
                _index(_join(path, "ua_samples"), index),
                "UA 样例必须是非空字符串",
            )
            continue
        issues.extend(
            _ua_issues(
                model,
                ua,
                path=_index(_join(path, "ua_samples"), index),
                registries=registries,
                applies_chrome_matrix=applies_chrome_matrix,
            )
        )

    return _finalize(issues)


def _optional_number(value: Any) -> float | None:
    return float(value) if _is_number(value) else None


def _optional_int(value: Any) -> int | None:
    return int(value) if _is_integer(value) else None


def _variant_versions(model: Mapping[str, Any]) -> list[str]:
    os_object = model.get("os")
    if not isinstance(os_object, Mapping):
        return []
    variants = os_object.get("variants")
    if not isinstance(variants, list):
        return []
    versions: list[str] = []
    for variant in variants:
        if isinstance(variant, Mapping) and isinstance(variant.get("version"), str):
            versions.append(variant["version"])
    return versions


def validate_ua(
    model: Any,
    user_agent: str,
    *,
    registries: Registries | None = None,
    path: str = "$",
    applies_chrome_matrix: bool = True,
) -> list[Issue]:
    """UA ↔ 机型规格一致性（计划书 §七：UA 与身份一致 / 桌面不混入 / Chrome 区间）。

    Pixel/{n} 必须等于 display.physical.width_px；Device/Apple(...) 必须等于
    identity.marketname（无型号记录跳过）；UA 里的系统版本必须来自 os.variants；
    Chrome/{major} 落在 min_sdk_matrix[Android 版本] 的区间内（表里登记 chrome_max
    才判上限，缺省/null 跳过）：低于下限报 ua.chrome_below_min_sdk，高于上限报
    ua.chrome_above_max_sdk。applies_chrome_matrix=False 时上下限都不套用，供 App
    内嵌壳使用——TBS 自带 WebView 落后于系统 Chrome 是正常现象；
    桌面 UA 不得进移动池。
    """
    if not isinstance(model, Mapping):
        return [Issue("error", "model.not_object", "$", "机型记录必须是 JSON 对象")]
    if not isinstance(user_agent, str) or not user_agent.strip():
        return [Issue("error", "ua.not_string", path, "UA 必须是非空字符串")]
    return _finalize(
        _ua_issues(
            model,
            user_agent,
            path=path,
            registries=registries,
            applies_chrome_matrix=applies_chrome_matrix,
        )
    )


def _ua_issues(
    model: Mapping[str, Any],
    user_agent: str,
    *,
    path: str,
    registries: Registries | None,
    applies_chrome_matrix: bool = True,
) -> list[Issue]:
    issues: list[Issue] = []
    text = user_agent

    if _DESKTOP_UA_RE.search(text) and not _MOBILE_UA_RE.search(text):
        issues.append(
            Issue(
                "error",
                "ua.desktop_in_mobile_pool",
                path,
                "桌面 UA 不得出现在移动池（含 Windows NT / Intel Mac / X11 Linux 标记）",
            )
        )

    identity = (
        model.get("identity") if isinstance(model.get("identity"), Mapping) else {}
    )
    display = model.get("display") if isinstance(model.get("display"), Mapping) else {}
    physical = (
        display.get("physical") if isinstance(display.get("physical"), Mapping) else {}
    )
    width_px = _optional_int(physical.get("width_px"))
    marketname = identity.get("marketname")

    pixel_match = _PIXEL_RE.search(text)
    if pixel_match:
        pixel_width = int(pixel_match.group(1))
        if width_px is None:
            issues.append(
                Issue(
                    "warning",
                    "ua.pixel_without_spec",
                    path,
                    f"UA 带 Pixel/{pixel_width}，但 display.physical.width_px 为空，无法核对",
                )
            )
        elif pixel_width != width_px:
            issues.append(
                Issue(
                    "error",
                    "ua.pixel_width_mismatch",
                    path,
                    f"UA Pixel/{pixel_width} 与 display.physical.width_px={width_px} 不一致",
                )
            )

    # 无型号记录（identity.model = null，family 如 iphone-generic）没有可核对的
    # 机型名，Device/Apple(...) 一律跳过；平台/系统版本一致性仍照常校验。
    identity_model = identity.get("model")
    generic_model = not isinstance(identity_model, str) or not identity_model.strip()

    apple_match = _APPLE_DEVICE_RE.search(text)
    if apple_match and not generic_model:
        device_name = apple_match.group(1).strip()
        if not isinstance(marketname, str) or not marketname.strip():
            issues.append(
                Issue(
                    "warning",
                    "ua.device_apple_without_marketname",
                    path,
                    f"UA 带 Device/Apple({device_name})，但 identity.marketname 为空，无法核对",
                )
            )
        elif device_name != marketname:
            issues.append(
                Issue(
                    "error",
                    "ua.device_apple_mismatch",
                    path,
                    f"UA Device/Apple({device_name}) 与 identity.marketname={marketname!r} 不一致",
                )
            )

    chrome_match = _CHROME_RE.search(text)
    android_match = _ANDROID_RE.search(text)
    if (
        applies_chrome_matrix
        and registries is not None
        and chrome_match is not None
        and android_match is not None
    ):
        android_version = android_match.group(1)
        chrome_major = int(chrome_match.group(1))
        minimum = registries.chrome_min_for(android_version)
        if minimum is not None and chrome_major < minimum:
            issues.append(
                Issue(
                    "error",
                    "ua.chrome_below_min_sdk",
                    path,
                    f"Chrome/{chrome_match.group(1)} 低于 Android {android_version} 的"
                    f"下限 {minimum}（min_sdk_matrix）",
                )
            )
        # 上限只在表里显式登记 chrome_max 时才判；null/缺省 = 未知上限，跳过。
        maximum = registries.chrome_max_for(android_version)
        if maximum is not None and chrome_major > maximum:
            issues.append(
                Issue(
                    "error",
                    "ua.chrome_above_max_sdk",
                    path,
                    f"Chrome/{chrome_match.group(1)} 高于 Android {android_version} 的"
                    f"上限 {maximum}（min_sdk_matrix）",
                )
            )

    ua_version = _ua_os_version(text)
    versions = _variant_versions(model)
    if ua_version is not None and versions:
        ua_key = _version_key(ua_version)
        matched = False
        if ua_key is not None:
            for version in versions:
                variant_key = _version_key(version)
                if (
                    variant_key is not None
                    and _compare_versions(ua_key, variant_key) == 0
                ):
                    matched = True
                    break
        if not matched:
            issues.append(
                Issue(
                    "error",
                    "ua.os_version_not_in_variants",
                    path,
                    f"UA 系统版本 {ua_version} 不在 os.variants {versions} 内",
                )
            )
    return issues


def _ua_os_version(user_agent: str) -> str | None:
    android_match = _ANDROID_RE.search(user_agent)
    if android_match:
        return android_match.group(1)
    ios_match = _IOS_OS_RE.search(user_agent)
    if ios_match:
        # 完整版本（含 patch）：18_7_8 → 18.7.8；不能截成主版本，否则会把
        # 14.0.1 这类真实变体误判为不在 os.variants 内。
        return ios_match.group(1).replace("_", ".")
    return None


# ---------------------------------------------------------------------------
# 版本池 / 壳规范 / 轮内一致
# ---------------------------------------------------------------------------


def validate_version(
    document: Any, *, app: str | None = None, path: str = "$"
) -> list[Issue]:
    """校验一份 specs/versions/<app>.json（计划书 §五）。

    覆盖：版本联动（ver + hex + xweb + mmwebsdk 必须在同一条 pool entry 里）、
    ratio 键必须来自 pool 且合计为 1、平台池非空。app 缺省取文档的 app 字段。
    hex 是微信专属字段：只有 app=wechat 缺 hex 才告警（version.hex_missing），
    QQ / Soul 的 hex=null / 缺省表示「不适用」，不产生任何 issue；它们自有的
    token（build/appid/tbs/mqq 等）用显式字段表达。
    """
    issues: list[Issue] = []
    if not isinstance(document, Mapping):
        return [Issue("error", "version.not_object", path, "版本规范必须是 JSON 对象")]

    def add(level: str, code: str, sub_path: str, message: str) -> None:
        issues.append(Issue(level, code, sub_path, message))

    app_name = app if isinstance(app, str) and app.strip() else document.get("app")
    if not isinstance(app_name, str) or not app_name.strip():
        add(
            "error",
            "version.app_missing",
            _join(path, "app"),
            "缺少 app（wechat / qq / soul）",
        )
        app_name = None
    elif app_name not in _VERSIONS_APPS:
        add(
            "error",
            "version.app_invalid",
            _join(path, "app"),
            f"app 必须是 {list(_VERSIONS_APPS)} 之一：{app_name!r}",
        )

    pools = [
        (key, document.get(key)) for key in _VERSION_PLATFORM_KEYS if key in document
    ]
    if not pools:
        add(
            "error",
            "version.platform_missing",
            path,
            "至少需要一个平台池（android / iphone / ipad / ios）",
        )

    for platform, pool_document in pools:
        base = _join(path, platform)
        if not isinstance(pool_document, Mapping):
            add("error", "version.pool_not_object", base, "平台池必须是 JSON 对象")
            continue
        pool = pool_document.get("pool")
        if not isinstance(pool, list) or not pool:
            add(
                "error",
                "version.pool_empty",
                _join(base, "pool"),
                "pool 必须是非空数组",
            )
            continue

        versions: list[str] = []
        hex_index: dict[str, str] = {}
        required_linkage = (
            _VERSION_LINKAGE.get((app_name, platform), ()) if app_name else ()
        )
        for index, entry in enumerate(pool):
            entry_path = _index(_join(base, "pool"), index)
            if not isinstance(entry, Mapping):
                add(
                    "error",
                    "version.entry_not_object",
                    entry_path,
                    "pool 条目必须是 JSON 对象",
                )
                continue
            ver = entry.get("ver")
            if _version_key(ver) is None:
                add(
                    "error",
                    "version.ver_invalid",
                    _join(entry_path, "ver"),
                    f"ver 必须是点分数字：{ver!r}",
                )
            else:
                assert isinstance(ver, str)
                if ver in versions:
                    add(
                        "error",
                        "version.duplicate_version",
                        _join(entry_path, "ver"),
                        f"版本 {ver} 在 pool 中重复",
                    )
                else:
                    versions.append(ver)

            # hex 是微信专属字段（MicroMessenger/{ver}(0x28…/0x18…)）：只有 wechat
            # 池需要它。其它 app 的 hex=null / 缺省表示「不适用」，不是「缺失」，
            # 不产生任何 issue；QQ/Soul 的自有 token 用 build/appid/tbs/mqq 等显式字段。
            if app_name == "wechat":
                hex_value = entry.get("hex")
                if hex_value is None:
                    add(
                        "warning",
                        "version.hex_missing",
                        _join(entry_path, "hex"),
                        "微信 hex 未登记：该版本不参与合成（不猜码，计划书 §五 规则 3）",
                    )
                elif not isinstance(hex_value, str) or not _HEX_RE.fullmatch(hex_value):
                    add(
                        "error",
                        "version.hex_invalid",
                        _join(entry_path, "hex"),
                        f"hex 必须是 0x + 8 位十六进制：{hex_value!r}",
                    )
                else:
                    normalized = hex_value.lower()
                    if normalized in hex_index:
                        add(
                            "warning",
                            "version.duplicate_hex",
                            _join(entry_path, "hex"),
                            f"hex {hex_value} 与 {hex_index[normalized]} 重复",
                        )
                    else:
                        hex_index[normalized] = f"{base}.pool[{index}]"

            for field in required_linkage:
                if field == "hex":
                    continue  # 已按「缺 hex 不参与合成」单独判定
                value = entry.get(field)
                if not isinstance(value, str) or not value.strip():
                    add(
                        "warning",
                        "version.linkage_missing",
                        _join(entry_path, field),
                        f"{app_name}/{platform} 缺 {field}：该版本不参与合成",
                    )

            for field, pattern in _LINKAGE_PATTERNS.items():
                value = entry.get(field)
                if value is None:
                    continue
                if not isinstance(value, str) or not pattern.fullmatch(value):
                    add(
                        "error",
                        "version.linkage_invalid",
                        _join(entry_path, field),
                        f"{field} 格式非法：{value!r}",
                    )

            min_key = _version_key(entry.get("min_os"))
            max_key = _version_key(entry.get("max_os"))
            if (
                min_key is not None
                and max_key is not None
                and _compare_versions(min_key, max_key) > 0
            ):
                add(
                    "error",
                    "version.os_range_invalid",
                    entry_path,
                    f"min_os={entry.get('min_os')!r} 高于 max_os={entry.get('max_os')!r}",
                )

        ratio = pool_document.get("ratio")
        if ratio is None:
            add("error", "version.ratio_missing", _join(base, "ratio"), "缺少 ratio")
        elif not isinstance(ratio, Mapping):
            add(
                "error",
                "version.ratio_not_object",
                _join(base, "ratio"),
                "ratio 必须是 JSON 对象",
            )
        else:
            weights: list[float] = []
            for token, weight in ratio.items():
                ratio_path = _join(_join(base, "ratio"), str(token))
                if not isinstance(token, str) or token not in versions:
                    add(
                        "error",
                        "version.ratio_unknown",
                        ratio_path,
                        f"ratio 键 {token!r} 不在 pool 中（版本必须先登记四元组）",
                    )
                number = _optional_number(weight)
                if number is None or number < 0 or number > 1:
                    add(
                        "error",
                        "version.ratio_invalid",
                        ratio_path,
                        f"占比必须是 0~1 的数字：{weight!r}",
                    )
                    continue
                weights.append(number)
            if weights and abs(sum(weights) - 1.0) > RATIO_SUM_TOLERANCE:
                add(
                    "error",
                    "version.ratio_sum",
                    _join(base, "ratio"),
                    f"占比合计 {sum(weights):.6f} ≠ 1",
                )

        rev_policy = pool_document.get("rev_policy")
        if rev_policy is not None and rev_policy not in _REV_POLICIES:
            add(
                "error",
                "version.rev_policy_invalid",
                _join(base, "rev_policy"),
                f"rev_policy 必须是 {list(_REV_POLICIES)} 之一或 null",
            )
        abi = pool_document.get("abi")
        if abi is not None and (
            not isinstance(abi, list) or any(not isinstance(item, str) for item in abi)
        ):
            add(
                "error",
                "version.abi_invalid",
                _join(base, "abi"),
                "abi 必须是字符串数组",
            )

    return _finalize(issues)


_SHELL_COLLECTION_APPS: tuple[str, ...] = ("wechat", "qq", "soul", "browser", "webview")

#: 壳对机型规格的需求声明（shell.requires 的合法取值）。
SHELL_REQUIREMENTS: tuple[str, ...] = ("model", "display", "build")


def _lookup_shell(document: Any, shell_id: Any) -> Mapping[str, Any] | None:
    """从集合 / 单壳 / {id: shell} 映射里按 id 取单壳；找不到返回 None。"""
    if not isinstance(document, Mapping) or not isinstance(shell_id, str):
        return None
    shells = document.get("shells")
    if isinstance(shells, list):
        for shell in shells:
            if isinstance(shell, Mapping) and shell.get("id") == shell_id:
                return shell
        return None
    if document.get("id") == shell_id:
        return document
    candidate = document.get(shell_id)
    if isinstance(candidate, Mapping) and candidate.get("id", shell_id) == shell_id:
        return candidate
    return None


def _lookup_model(models: Any, model_id: Any) -> Mapping[str, Any] | None:
    if models is None or not isinstance(model_id, str):
        return None
    if isinstance(models, Mapping):
        candidate = models.get(model_id)
        return candidate if isinstance(candidate, Mapping) else None
    for model in models:
        if isinstance(model, Mapping) and model.get("id") == model_id:
            return model
    return None


def _models_iter(models: Any) -> list[Mapping[str, Any]]:
    if models is None:
        return []
    if isinstance(models, Mapping):
        return [item for item in models.values() if isinstance(item, Mapping)]
    return [item for item in models if isinstance(item, Mapping)]


def check_shell_requires(
    shell: Any,
    model: Any,
    *,
    variant_index: int | None = None,
    path: str = "$",
) -> list[Issue]:
    """按壳的 requires 声明检查机型是否满足合成条件。

    合法取值：model（identity.model 非空）、display（physical.width_px /
    density_dpi / css.pixel_ratio 非空）、build（选中变体的 build.id 非空；
    variant_index 为 None 时要求至少一个变体有 build.id）。不满足返回
    shell.requires_unsatisfied（error），路径指向缺字段的模型位置，方便编译
    报告直接列出「哪台机缺哪项」。
    """
    if not isinstance(shell, Mapping):
        return [Issue("error", "shell.not_object", path, "壳规范必须是 JSON 对象")]
    requires = shell.get("requires")
    if requires is None:
        return []
    if not isinstance(requires, list):
        return [
            Issue(
                "error",
                "shell.requires_invalid",
                _join(path, "requires"),
                "requires 必须是数组（可选 model / display / build）",
            )
        ]
    if not isinstance(model, Mapping):
        return [Issue("error", "model.not_object", path, "机型记录必须是 JSON 对象")]

    issues: list[Issue] = []
    shell_id = shell.get("id")
    identity = (
        model.get("identity") if isinstance(model.get("identity"), Mapping) else {}
    )

    if "model" in requires:
        value = identity.get("model")
        if not isinstance(value, str) or not value.strip():
            family = identity.get("family")
            issues.append(
                Issue(
                    "error",
                    "shell.requires_unsatisfied",
                    _join(_join(path, "identity"), "model"),
                    f"壳 {shell_id} 需要 identity.model；当前为 null（family={family!r}），"
                    "无型号记录不参与该壳合成",
                )
            )

    if "display" in requires:
        display = (
            model.get("display") if isinstance(model.get("display"), Mapping) else {}
        )
        physical = (
            display.get("physical")
            if isinstance(display.get("physical"), Mapping)
            else {}
        )
        css = display.get("css") if isinstance(display.get("css"), Mapping) else {}
        missing: list[str] = []
        width = physical.get("width_px")
        dpi = physical.get("density_dpi")
        ratio = css.get("pixel_ratio")
        if not _is_number(width) or float(width) <= 0:
            missing.append("display.physical.width_px")
        if not _is_number(dpi) or float(dpi) <= 0:
            missing.append("display.physical.density_dpi")
        if not _is_number(ratio) or float(ratio) <= 0:
            missing.append("display.css.pixel_ratio")
        if missing:
            issues.append(
                Issue(
                    "error",
                    "shell.requires_unsatisfied",
                    _join(path, "display"),
                    f"壳 {shell_id} 需要 display 规格，缺：{', '.join(missing)}",
                )
            )

    if "build" in requires:
        os_object = model.get("os") if isinstance(model.get("os"), Mapping) else {}
        variants = os_object.get("variants")
        candidates: list[Any] = []
        if isinstance(variants, list):
            if variant_index is None:
                candidates = list(variants)
            elif (
                isinstance(variant_index, int)
                and not isinstance(variant_index, bool)
                and 0 <= variant_index < len(variants)
            ):
                candidates = [variants[variant_index]]
        has_build = any(
            isinstance(variant, Mapping)
            and isinstance(variant.get("build"), Mapping)
            and isinstance(variant["build"].get("id"), str)
            and variant["build"]["id"].strip()
            for variant in candidates
        )
        if not has_build:
            scope = (
                f"os.variants[{variant_index}]"
                if variant_index is not None
                else "os.variants[*]"
            )
            issues.append(
                Issue(
                    "error",
                    "shell.requires_unsatisfied",
                    _join(path, "os.variants"),
                    f"壳 {shell_id} 需要 build.id，但 {scope} 没有可用的 Build 串",
                )
            )

    return _finalize(issues)


def validate_shell(
    document: Any,
    *,
    path: str = "$",
    models: Any = None,
) -> list[Issue]:
    """校验壳规范：集合文档（specs/shells/<app>.json）或单个壳（夹具/增量）。

    集合形态额外校验 app 合法、shells 非空、壳 id 全局唯一；每个壳沿用单壳规则
    （模板槽位 {token} 必须在 tokens 声明、来源指针格式、未使用 token 告警、
    variants[].id 唯一、invariants 的 kind / tolerance、tables 形状）。
    models 可选：传机型记录（序列或 id→记录映射）时，按 shell.requires 逐台检查
    平台相同的机型，缺 model/display/build 的记录返回 shell.requires_unsatisfied。
    """
    if not isinstance(document, Mapping):
        return [Issue("error", "shell.not_object", path, "壳规范必须是 JSON 对象")]
    if "shells" in document:
        return _validate_shell_collection(document, path=path, models=models)
    issues = _validate_single_shell(document, path=path)
    issues.extend(_check_requires_against_models(document, models, path=path))
    return _finalize(issues)


def _check_requires_against_models(
    shell: Any, models: Any, *, path: str
) -> list[Issue]:
    if models is None or not isinstance(shell, Mapping):
        return []
    platform = shell.get("platform")
    issues: list[Issue] = []
    for model in _models_iter(models):
        if model.get("platform") != platform:
            continue
        model_id = model.get("id") or "unknown"
        issues.extend(check_shell_requires(shell, model, path=f"$.models[{model_id}]"))
    return issues


def _validate_shell_collection(
    document: Mapping[str, Any], *, path: str, models: Any = None
) -> list[Issue]:
    issues: list[Issue] = []

    def add(level: str, code: str, sub_path: str, message: str) -> None:
        issues.append(Issue(level, code, sub_path, message))

    app = document.get("app")
    if app not in _SHELL_COLLECTION_APPS:
        add(
            "error",
            "shell.collection_app_invalid",
            _join(path, "app"),
            f"app 必须是 {list(_SHELL_COLLECTION_APPS)} 之一",
        )
    shells = document.get("shells")
    if not isinstance(shells, list) or not shells:
        add(
            "error",
            "shell.collection_shells_empty",
            _join(path, "shells"),
            "shells 必须是非空数组",
        )
        return _finalize(issues)
    seen_ids: set[str] = set()
    for index, shell in enumerate(shells):
        shell_path = _index(_join(path, "shells"), index)
        issues.extend(_validate_single_shell(shell, path=shell_path))
        issues.extend(_check_requires_against_models(shell, models, path=shell_path))
        if isinstance(shell, Mapping):
            shell_id = shell.get("id")
            if isinstance(shell_id, str):
                if shell_id in seen_ids:
                    add(
                        "error",
                        "shell.duplicate_id",
                        _join(shell_path, "id"),
                        f"壳 id {shell_id} 在集合里重复",
                    )
                else:
                    seen_ids.add(shell_id)
    return _finalize(issues)


def _validate_single_shell(document: Any, *, path: str = "$") -> list[Issue]:
    """校验单个壳文档（计划书 §3.4）。"""
    issues: list[Issue] = []
    if not isinstance(document, Mapping):
        return [Issue("error", "shell.not_object", path, "壳规范必须是 JSON 对象")]

    def add(level: str, code: str, sub_path: str, message: str) -> None:
        issues.append(Issue(level, code, sub_path, message))

    shell_id = document.get("id")
    if not isinstance(shell_id, str) or not _SHELL_ID_RE.fullmatch(shell_id):
        add("error", "shell.id_invalid", _join(path, "id"), "id 必须是全小写的稳定标识")
    app = document.get("app")
    if app not in _SHELL_APPS:
        add(
            "error",
            "shell.app_invalid",
            _join(path, "app"),
            f"app 必须是 {list(_SHELL_APPS)} 之一",
        )
    platform = document.get("platform")
    if platform not in PLATFORMS:
        add(
            "error",
            "shell.platform_invalid",
            _join(path, "platform"),
            f"platform 必须是 {list(PLATFORMS)} 之一",
        )

    template = document.get("template")
    tokens = document.get("tokens")
    declared: set[str] = set()
    if not isinstance(template, str) or not template.strip():
        add(
            "error",
            "shell.template_missing",
            _join(path, "template"),
            "template 必须是非空字符串",
        )
    if not isinstance(tokens, Mapping):
        add(
            "error",
            "shell.tokens_missing",
            _join(path, "tokens"),
            "tokens 必须是 JSON 对象",
        )
        tokens = {}
    else:
        declared = {str(name) for name in tokens}
        for name, spec in tokens.items():
            token_path = _join(_join(path, "tokens"), str(name))
            if not isinstance(name, str) or name not in _PLACEHOLDER_RE.findall(
                "{" + str(name) + "}"
            ):
                add(
                    "error",
                    "shell.token_name_invalid",
                    token_path,
                    f"token 名必须匹配 [a-z0-9_]+：{name!r}",
                )
            if not isinstance(spec, Mapping):
                add(
                    "error",
                    "shell.token_not_object",
                    token_path,
                    "token 规格必须是 JSON 对象",
                )
                continue
            source = spec.get("source")
            if not isinstance(source, str) or not _TOKEN_SOURCE_RE.fullmatch(source):
                add(
                    "error",
                    "shell.token_source_invalid",
                    _join(token_path, "source"),
                    f"token 来源必须是点分小写标识（如 model.identity.model）：{source!r}",
                )
            if not isinstance(spec.get("required"), bool):
                add(
                    "error",
                    "shell.token_required_invalid",
                    _join(token_path, "required"),
                    "required 必须是布尔值",
                )

    placeholders = (
        set(_PLACEHOLDER_RE.findall(template)) if isinstance(template, str) else set()
    )
    for name in sorted(placeholders - declared):
        add(
            "error",
            "shell.token_undeclared",
            _join(_join(path, "tokens"), name),
            f"模板槽位 {{{name}}} 未在 tokens 声明",
        )

    used = set(placeholders)
    variants = document.get("variants")
    if variants is not None:
        if not isinstance(variants, list):
            add(
                "error",
                "shell.variants_not_array",
                _join(path, "variants"),
                "variants 必须是数组",
            )
        else:
            seen_variant_ids: set[str] = set()
            for index, variant in enumerate(variants):
                variant_path = _index(_join(path, "variants"), index)
                if not isinstance(variant, Mapping):
                    add(
                        "error",
                        "shell.variant_not_object",
                        variant_path,
                        "variant 必须是 JSON 对象",
                    )
                    continue
                variant_id = variant.get("id")
                if not isinstance(variant_id, str) or not _SHELL_ID_RE.fullmatch(
                    variant_id
                ):
                    add(
                        "error",
                        "shell.variant_id_invalid",
                        _join(variant_path, "id"),
                        "variant.id 必须是全小写标识",
                    )
                elif variant_id in seen_variant_ids:
                    add(
                        "error",
                        "shell.variant_duplicate",
                        _join(variant_path, "id"),
                        f"variant.id {variant_id} 重复",
                    )
                else:
                    seen_variant_ids.add(variant_id)
                when = variant.get("when")
                if not isinstance(when, Mapping):
                    add(
                        "error",
                        "shell.variant_when_not_object",
                        _join(variant_path, "when"),
                        "when 必须是 JSON 对象",
                    )
                variant_template = variant.get("template")
                if variant_template is not None and not isinstance(
                    variant_template, str
                ):
                    add(
                        "error",
                        "shell.variant_template_invalid",
                        _join(variant_path, "template"),
                        "variant.template 必须是字符串或 null",
                    )
                elif isinstance(variant_template, str):
                    variant_placeholders = set(
                        _PLACEHOLDER_RE.findall(variant_template)
                    )
                    used |= variant_placeholders
                    for name in sorted(variant_placeholders - declared):
                        add(
                            "error",
                            "shell.token_undeclared",
                            _join(_join(path, "tokens"), name),
                            f"variant 模板槽位 {{{name}}} 未在 tokens 声明",
                        )

    for name in sorted(declared - used):
        add(
            "warning",
            "shell.token_unused",
            _join(_join(path, "tokens"), name),
            f"token {name} 未出现在任何模板",
        )

    constants = document.get("constants")
    if constants is not None:
        if not isinstance(constants, Mapping):
            add(
                "error",
                "shell.constants_not_object",
                _join(path, "constants"),
                "constants 必须是 JSON 对象",
            )
        else:
            for name, value in constants.items():
                constant_path = _join(_join(path, "constants"), str(name))
                if not isinstance(name, str) or not name:
                    add(
                        "error",
                        "shell.constant_name_invalid",
                        constant_path,
                        "constants 键必须是非空字符串",
                    )
                if value is not None and not isinstance(value, (str, int, float, bool)):
                    add(
                        "error",
                        "shell.constant_value_invalid",
                        constant_path,
                        "constants 值必须是字符串 / 数字 / 布尔 / null",
                    )

    invariants = document.get("invariants")
    if invariants is not None:
        if not isinstance(invariants, list):
            add(
                "error",
                "shell.invariants_not_array",
                _join(path, "invariants"),
                "invariants 必须是数组",
            )
        else:
            seen_invariant_ids: set[str] = set()
            for index, invariant in enumerate(invariants):
                invariant_path = _index(_join(path, "invariants"), index)
                if not isinstance(invariant, Mapping):
                    add(
                        "error",
                        "shell.invariant_not_object",
                        invariant_path,
                        "invariant 必须是 JSON 对象",
                    )
                    continue
                invariant_id = invariant.get("id")
                if not isinstance(invariant_id, str) or not _SHELL_ID_RE.fullmatch(
                    invariant_id
                ):
                    add(
                        "error",
                        "shell.invariant_id_invalid",
                        _join(invariant_path, "id"),
                        "invariant.id 必须是全小写标识",
                    )
                elif invariant_id in seen_invariant_ids:
                    add(
                        "error",
                        "shell.invariant_duplicate",
                        _join(invariant_path, "id"),
                        f"invariant.id {invariant_id} 重复",
                    )
                else:
                    seen_invariant_ids.add(invariant_id)
                kind = invariant.get("kind")
                if kind not in _SHELL_INVARIANT_KINDS:
                    add(
                        "error",
                        "shell.invariant_kind_invalid",
                        _join(invariant_path, "kind"),
                        f"kind 必须是 {list(_SHELL_INVARIANT_KINDS)} 之一",
                    )
                lhs = invariant.get("lhs")
                if not isinstance(lhs, str) or not lhs.strip():
                    add(
                        "error",
                        "shell.invariant_lhs_missing",
                        _join(invariant_path, "lhs"),
                        "lhs 必须是非空字符串",
                    )
                tolerance = invariant.get("tolerance")
                if tolerance is not None and (
                    not _is_number(tolerance) or tolerance < 0
                ):
                    add(
                        "error",
                        "shell.invariant_tolerance_invalid",
                        _join(invariant_path, "tolerance"),
                        "tolerance 必须是 ≥0 的数字或 null",
                    )

    requires = document.get("requires")
    if requires is not None:
        if not isinstance(requires, list):
            add(
                "error",
                "shell.requires_invalid",
                _join(path, "requires"),
                "requires 必须是数组（可选 model / display / build）",
            )
        else:
            seen_requires: set[str] = set()
            for index, requirement in enumerate(requires):
                requirement_path = _index(_join(path, "requires"), index)
                if requirement not in SHELL_REQUIREMENTS:
                    add(
                        "error",
                        "shell.requires_invalid",
                        requirement_path,
                        f"requires 只能是 {list(SHELL_REQUIREMENTS)} 之一：{requirement!r}",
                    )
                elif requirement in seen_requires:
                    add(
                        "error",
                        "shell.requires_duplicate",
                        requirement_path,
                        f"requires 重复声明 {requirement!r}",
                    )
                else:
                    seen_requires.add(requirement)

    applies_chrome_matrix = document.get("applies_chrome_matrix")
    if applies_chrome_matrix is not None and not isinstance(
        applies_chrome_matrix, bool
    ):
        add(
            "error",
            "shell.applies_chrome_matrix_invalid",
            _join(path, "applies_chrome_matrix"),
            "applies_chrome_matrix 必须是布尔值（系统浏览器/WebView=true，App 内嵌=false）",
        )

    tables = document.get("tables")
    if tables is not None:
        if not isinstance(tables, Mapping):
            add(
                "error",
                "shell.tables_not_object",
                _join(path, "tables"),
                "tables 必须是 JSON 对象",
            )
        else:
            for table_name, table in tables.items():
                table_path = _join(_join(path, "tables"), str(table_name))
                if not isinstance(table_name, str) or not table_name:
                    add(
                        "error",
                        "shell.table_name_invalid",
                        table_path,
                        "tables 键必须是非空字符串",
                    )
                if not isinstance(table, Mapping):
                    add(
                        "error",
                        "shell.table_not_object",
                        table_path,
                        "每个 table 必须是 JSON 对象",
                    )
                    continue
                for key, value in table.items():
                    if not isinstance(key, str) or not key:
                        add(
                            "error",
                            "shell.table_key_invalid",
                            _join(table_path, str(key)),
                            "table 键必须是非空字符串（如系统大版本 16）",
                        )
                    if value is not None and not isinstance(
                        value, (str, int, float, bool)
                    ):
                        add(
                            "error",
                            "shell.table_value_invalid",
                            _join(table_path, str(key)),
                            "table 值必须是字符串 / 数字 / 布尔 / null",
                        )

    return _finalize(issues)


def validate_round(
    picks: Any,
    *,
    path: str = "$",
    models: Any = None,
    shells: Any = None,
) -> list[Issue]:
    """轮内一致（计划书 §七）：同一 device_id 的四个壳必须共用同一个 os.variants[i]。

    picks 是同一轮取样的记录序列，每条至少带 device_id / model_id / variant_index。
    可选：pick 带 shell（单壳）或 shell_id，并传 shells（集合/单壳/映射）与 models
    （id→记录或序列）时，按壳的 requires 检查该轮 variant 是否满足条件，不满足返回
    shell.requires_unsatisfied（路径指向该 pick）。返回列表已排序去重。
    """
    issues: list[Issue] = []
    if not isinstance(picks, (list, tuple)):
        return [Issue("error", "round.not_sequence", path, "picks 必须是序列")]
    signatures: dict[str, tuple[Any, Any]] = {}
    for index, pick in enumerate(picks):
        pick_path = _index(path, index)
        if not isinstance(pick, Mapping):
            issues.append(
                Issue(
                    "error", "round.pick_not_object", pick_path, "pick 必须是 JSON 对象"
                )
            )
            continue
        device_id = pick.get("device_id")
        if not isinstance(device_id, str) or not device_id.strip():
            issues.append(
                Issue(
                    "error",
                    "round.device_id_missing",
                    _join(pick_path, "device_id"),
                    "pick 缺少 device_id",
                )
            )
            continue
        model_id = pick.get("model_id")
        if not isinstance(model_id, str) or not model_id.strip():
            issues.append(
                Issue(
                    "error",
                    "round.model_id_missing",
                    _join(pick_path, "model_id"),
                    "pick 缺少 model_id",
                )
            )
        variant_index = pick.get("variant_index")
        if variant_index is None:
            issues.append(
                Issue(
                    "error",
                    "round.variant_missing",
                    _join(pick_path, "variant_index"),
                    "pick 缺少 variant_index",
                )
            )
        signature = (model_id, variant_index)
        previous = signatures.get(device_id)
        if previous is None:
            signatures[device_id] = signature
        elif previous != signature:
            issues.append(
                Issue(
                    "error",
                    "round.variant_inconsistent",
                    pick_path,
                    f"同一 device_id {device_id} 未共用同一个 os.variants[i]："
                    f"先 {previous!r}，后 {signature!r}",
                )
            )

        model = pick.get("model")
        if not isinstance(model, Mapping):
            model = _lookup_model(models, model_id)
        shell = pick.get("shell")
        if not isinstance(shell, Mapping):
            shell = _lookup_shell(shells, pick.get("shell_id"))
        if isinstance(shell, Mapping) and isinstance(model, Mapping):
            issues.extend(
                check_shell_requires(
                    shell,
                    model,
                    variant_index=(
                        variant_index
                        if isinstance(variant_index, int)
                        and not isinstance(variant_index, bool)
                        else None
                    ),
                    path=pick_path,
                )
            )
    return _finalize(issues)
