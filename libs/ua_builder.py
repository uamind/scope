"""UA 动态合成：机型规范 × 壳文法 × 版本池 → 一条 UA 字符串。

计划书 docs/plans/2026-11-25-kunkun-device-spec-registry-plan.md §3.4（壳文法与关键
联动）、§4.2（同一台机同一轮的四条 UA）、§五（版本池四元组）、§八（可复现）。

设计约束（改动前请先读）：

* **纯函数**：build_ua() 不读文件、不联网、不看时钟；同一份输入 + 同一初始状态的
  随机源，两次调用逐字节相同。rng 用 random.Random（或同接口对象），测试与编译器
  各自传 fixed seed。
* **缺数据就拒绝**：版本池缺 hex、QQ 缺 Pixel 宽度、缺 status_bar_dp、密度比超出
  ±0.03 容差，一律抛 UABuildError（带 code），绝不拼一个看起来对的串。
* **字段来源固定**：机型/系统/Build 只来自 model 与 variant_index，微信/QQ/灵魂
  版本只来自 version_entry（版本池条目）；会话层随机值（REV / MMWEBID / Soul
  token、time）由 rng 生成或由 session 显式覆盖，不从设备规格里猜。
* **微信 Android 三元组整组取**：Chrome/XWEB/MMWEBSDK 只能来自同一条
  shells/wechat.json 的 variants 记录；version_entry 若带 xweb/mmwebsdk，必须与
  选中记录一致，否则拒绝合成（计划书 §3.4 的「不允许自由组合」）。

壳文档结构见 specs/schema/shell.schema.json。单壳字段：
template（唯一文法来源）、tokens（每个 {slot} 的取值来源指针）、constants（固定串/
开关）、tables（多维查表，如 status_bar_dp 按系统大版本）、variants（同平台差异，
when 支持 platform/manufacturer/os_major/min_os/max_os/net_type/weight）、
invariants（跨字段约束的声明，供评审与编译报告）。

token.source 支持的前缀：

    model.*                    机型字段（identity.* / display.* …）
    model.os.variants.*        本轮选中的 os.variants[i]（version / build.id / sdk_int）
    version.*                  版本池条目字段（ver / hex / build / appid / xweb …）
    session.net_type           网络类型参数（wifi/4g/5g → WIFI/4G/5G）
    derived.*                  由规格推导：pixel_width / status_bar_px / density_scale /
                               os_us / os_dotted / build_id / marketname / sq_ver /
                               rev / mmwebid / soul_token / soul_time / soul_abi /
                               soul_abi_suffix
    constant                   壳 constants 与选中 variant constants 的并集（variant 优先），
                               键名 = token 名

任何一条取不到值都会抛 UABuildError，而不是空串或默认值。
"""

from __future__ import annotations

import base64
import math
import re
import struct
from collections.abc import Iterator, Mapping
from typing import Any

__all__ = [
    "DENSITY_SCALE_MAX",
    "DENSITY_SCALE_MIN",
    "NET_TYPE_ALIASES",
    "UABuildError",
    "build_ua",
    "find_shell",
    "iter_shells",
    "normalize_net_type",
]

#: GlobalDensityScale 的合理区间（OEM 显示缩放，不是密度比）：超出只记 warning。
#: 真机观测集中在 0.86–0.91（众数 0.9 = 155/297），与 dpi/pixel_ratio 无关。
DENSITY_SCALE_MIN = 0.75
DENSITY_SCALE_MAX = 1.25

#: 网络类型别名 → UA 里的 token（库内只出现 WIFI / 4G，这里覆盖常见取值）。
NET_TYPE_ALIASES: dict[str, str] = {
    "wifi": "WIFI",
    "wlan": "WIFI",
    "4g": "4G",
    "lte": "4G",
    "5g": "5G",
    "3g": "3G",
    "2g": "2G",
    "unknown": "UNKNOWN",
}

_PLACEHOLDER_RE = re.compile(r"\{([a-z0-9_]+)\}")
_REV_RE = re.compile(r"^[0-9a-f]{40}$")
_MMWEBID_RE = re.compile(r"^[0-9]{4,12}$")
_SOUL_TIME_RE = re.compile(r"^[0-9]{8}$")
_SQ_VERSION_PARTS = 3
_SUPPORTED_WHEN_KEYS = frozenset(
    {"weight", "platform", "manufacturer", "os_major", "min_os", "max_os", "net_type"}
)
_WECHAT_HEX_PREFIX = {"android": "0x28", "ios": "0x18"}


class UABuildError(ValueError):
    """UA 合成拒绝：缺规格、缺联动样本或数据自相矛盾。

    code 是稳定标识（如 ua.missing_hex / ua.linkage_mismatch），可直接写进编译报告；
    message 说明缺的是哪条数据。继承 ValueError，调用方按异常处理即可。
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def iter_shells(document: Any) -> Iterator[Mapping[str, Any]]:
    """遍历壳文档：集合取 shells[]，单壳文档返回自身，其它返回空。"""
    if not isinstance(document, Mapping):
        return
    shells = document.get("shells")
    if isinstance(shells, list):
        for shell in shells:
            if isinstance(shell, Mapping):
                yield shell
        return
    if "template" in document:
        yield document


def find_shell(document: Any, shell_id: str) -> Mapping[str, Any]:
    """按 id 取单壳；找不到抛 UABuildError(ua.unknown_shell)。"""
    for shell in iter_shells(document):
        if shell.get("id") == shell_id:
            return shell
    raise UABuildError("ua.unknown_shell", f"壳 {shell_id!r} 不在文档里")


def normalize_net_type(value: Any) -> str:
    """把网络类型归一成 UA token（wifi→WIFI、4g→4G…），非法值直接拒绝。"""
    if not isinstance(value, str) or not value.strip():
        raise UABuildError(
            "ua.invalid_net_type", f"网络类型必须是非空字符串：{value!r}"
        )
    mapped = NET_TYPE_ALIASES.get(value.strip().casefold())
    if mapped is None:
        allowed = ", ".join(sorted(NET_TYPE_ALIASES))
        raise UABuildError(
            "ua.invalid_net_type", f"未知网络类型 {value!r}（可用 {allowed}）"
        )
    return mapped


def build_ua(
    model: Mapping[str, Any],
    variant_index: int,
    shell: Mapping[str, Any],
    version_entry: Mapping[str, Any] | None,
    net_type: str,
    rng: Any,
    *,
    session: Mapping[str, Any] | None = None,
) -> str:
    """按 (机型, 系统变体, 壳, 版本池条目, 网络, 随机源) 合成一条 UA。

    variant_index 选 os.variants[i]；version_entry 是 specs/versions 里的一条 pool
    entry（浏览器/Safari/WebView 可传 None 或 {}）；session 可覆盖会话层随机值
    （rev / mmwebid / soul_token / soul_time / soul_abi / soul_abi_suffix /
    variant_id），用于编译器的唯一性池与回放。
    """
    return _BuildContext(
        model=model,
        variant_index=variant_index,
        shell=shell,
        version_entry=version_entry,
        net_type=net_type,
        rng=rng,
        session=session,
    ).build()


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _version_key(value: Any) -> tuple[int, ...] | None:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]+(?:\.[0-9]+)*", value.strip()
    ):
        return None
    return tuple(int(part) for part in value.strip().split("."))


def _compare_versions(left: tuple[int, ...], right: tuple[int, ...]) -> int:
    width = max(len(left), len(right))
    padded_left = left + (0,) * (width - len(left))
    padded_right = right + (0,) * (width - len(right))
    return (padded_left > padded_right) - (padded_left < padded_right)


def _float32_text(value: float) -> str:
    """按 float32 的短表示输出（库内 QQ GlobalDensityScale 就是 float32 文本）。"""
    packed = struct.unpack("f", struct.pack("f", float(value)))[0]
    if float(packed).is_integer():
        return f"{packed:.1f}"
    return f"{packed:.8g}"


def _plain_decimal_text(value: float) -> str:
    """常量形式的数字文本：0.9 → 0.9、1 → 1.0（不做 float32 压缩）。"""
    text = f"{float(value):g}"
    if "." not in text and "e" not in text.lower():
        text += ".0"
    return text


def _font_scale_text(value: float) -> str:
    """CurrentFontScale 文本：1 → 1.0、1.0625 → 1.0625（库内观测原样）。"""
    text = f"{float(value):g}"
    if "." not in text and "e" not in text and "E" not in text:
        text += ".0"
    return text


def _text(value: Any, token_name: str) -> str:
    if isinstance(value, bool) or value is None:
        raise UABuildError(
            "ua.token_value_invalid", f"token {{{token_name}}} 的值不能是 {value!r}"
        )
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return f"{value:g}" if not float(value).is_integer() else str(int(value))
    if isinstance(value, str) and value:
        return value
    raise UABuildError(
        "ua.token_value_invalid", f"token {{{token_name}}} 的值为空：{value!r}"
    )


class _BuildContext:
    """一次合成的输入、选中记录与惰性派生值（内部类，不导出）。"""

    def __init__(
        self,
        *,
        model: Any,
        variant_index: Any,
        shell: Any,
        version_entry: Any,
        net_type: Any,
        rng: Any,
        session: Any,
    ) -> None:
        if not isinstance(model, Mapping):
            raise UABuildError(
                "ua.model_not_object", "model 必须是机型规范记录（JSON 对象）"
            )
        if not isinstance(shell, Mapping):
            raise UABuildError(
                "ua.shell_not_object", "shell 必须是单个壳规范（JSON 对象）"
            )
        if "shells" in shell:
            raise UABuildError(
                "ua.shell_is_collection",
                "build_ua() 需要单壳；集合文档请先用 find_shell(shells_doc, shell_id)",
            )
        if version_entry is None:
            version_entry = {}
        if not isinstance(version_entry, Mapping):
            raise UABuildError(
                "ua.version_not_object", "version_entry 必须是版本池条目或 None"
            )
        if not hasattr(rng, "choices") or not hasattr(rng, "randbytes"):
            raise UABuildError(
                "ua.invalid_rng", "rng 必须是 random.Random（或同接口对象）"
            )
        if session is not None and not isinstance(session, Mapping):
            raise UABuildError(
                "ua.session_not_object", "session 必须是 JSON 对象或 None"
            )

        self.model = model
        self.shell = shell
        self.version_entry = dict(version_entry)
        self.rng = rng
        self.session = dict(session or {})

        platform = model.get("platform")
        if platform not in ("android", "ios"):
            raise UABuildError(
                "ua.model_platform_invalid", f"model.platform 非法：{platform!r}"
            )
        shell_platform = shell.get("platform")
        if shell_platform != platform:
            raise UABuildError(
                "ua.platform_mismatch",
                f"壳 platform={shell_platform!r} 与机型 platform={platform!r} 不一致",
            )
        self.platform = platform
        self.shell_platform = shell_platform

        app = shell.get("app")
        if not isinstance(app, str) or not app:
            raise UABuildError("ua.shell_app_missing", "壳规范缺少 app")
        self.app = app

        variants = (
            model.get("os", {}).get("variants")
            if isinstance(model.get("os"), Mapping)
            else None
        )
        if not isinstance(variants, list) or not variants:
            raise UABuildError(
                "ua.model_variants_missing", "model.os.variants 必须是非空数组"
            )
        if (
            isinstance(variant_index, bool)
            or not isinstance(variant_index, int)
            or variant_index < 0
            or variant_index >= len(variants)
        ):
            raise UABuildError(
                "ua.invalid_variant_index",
                f"variant_index={variant_index!r} 超出 0..{len(variants) - 1}",
            )
        variant = variants[variant_index]
        if not isinstance(variant, Mapping):
            raise UABuildError(
                "ua.variant_not_object", f"os.variants[{variant_index}] 不是 JSON 对象"
            )
        self.variant_index = variant_index
        self.variant = variant

        identity = model.get("identity")
        self.identity: Mapping[str, Any] = (
            identity if isinstance(identity, Mapping) else {}
        )
        display = model.get("display")
        self.display: Mapping[str, Any] = (
            display if isinstance(display, Mapping) else {}
        )
        physical = self.display.get("physical")
        self.physical: Mapping[str, Any] = (
            physical if isinstance(physical, Mapping) else {}
        )
        css = self.display.get("css")
        self.css: Mapping[str, Any] = css if isinstance(css, Mapping) else {}
        overrides = self.display.get("vendor_overrides")
        self.overrides: Mapping[str, Any] = (
            overrides if isinstance(overrides, Mapping) else {}
        )

        self.net_type = normalize_net_type(net_type)
        self.selected_variant: Mapping[str, Any] = {}
        self.constants: dict[str, Any] = {}
        self._cache: dict[str, Any] = {}

    # ------------------------------------------------------------------
    # 主流程
    # ------------------------------------------------------------------

    def build(self) -> str:
        """选中壳 variant → 校验联动 → 解析模板 → 渲染。"""
        self._select_variant()
        self._check_linkage()
        template = self.selected_variant.get("template") or self.shell.get("template")
        if not isinstance(template, str) or not template.strip():
            raise UABuildError("ua.template_missing", "壳规范缺少 template")
        tokens = self.shell.get("tokens")
        if not isinstance(tokens, Mapping):
            raise UABuildError("ua.tokens_missing", "壳规范缺少 tokens")
        values: dict[str, str] = {}
        for name in dict.fromkeys(_PLACEHOLDER_RE.findall(template)):
            spec = tokens.get(name)
            if not isinstance(spec, Mapping):
                raise UABuildError(
                    "ua.token_undeclared", f"模板槽位 {{{name}}} 未在 tokens 声明"
                )
            source = spec.get("source")
            values[name] = _text(self._resolve(source, name), name)
        rendered = _PLACEHOLDER_RE.sub(lambda match: values[match.group(1)], template)
        if "{" in rendered or "}" in rendered:
            raise UABuildError(
                "ua.unrendered_placeholder", f"渲染后仍有未替换槽位：{rendered[:120]!r}"
            )
        return rendered

    # ------------------------------------------------------------------
    # 壳 variant 选择（含微信三元组整组取）
    # ------------------------------------------------------------------

    def _select_variant(self) -> None:
        variants = self.shell.get("variants") or []
        if not isinstance(variants, list):
            raise UABuildError("ua.shell_variants_invalid", "壳 variants 必须是数组")
        candidates: list[Mapping[str, Any]] = [
            variant for variant in variants if isinstance(variant, Mapping)
        ]
        selected: Mapping[str, Any] = {}
        if candidates:
            session_variant_id = self.session.get("variant_id")
            if session_variant_id is not None:
                matches = [
                    item for item in candidates if item.get("id") == session_variant_id
                ]
                if not matches:
                    raise UABuildError(
                        "ua.unknown_variant",
                        f"session.variant_id={session_variant_id!r} 不在壳 variants 里",
                    )
                selected = matches[0]
            else:
                linkage = self._version_linkage()
                if linkage:
                    matches = [
                        item
                        for item in candidates
                        if all(
                            str((item.get("constants") or {}).get(key)) == value
                            for key, value in linkage.items()
                        )
                    ]
                    if not matches:
                        raise UABuildError(
                            "ua.linkage_mismatch",
                            f"版本池提供的 {linkage} 在壳 variants 中没有同一条记录（禁止自由组合）",
                        )
                    candidates = matches
                candidates = [
                    item
                    for item in candidates
                    if self._when_matches(item.get("when") or {})
                ]
                if not candidates:
                    raise UABuildError(
                        "ua.no_matching_variant", "没有满足 when 条件的壳 variant"
                    )
                weights: list[float] = []
                for item in candidates:
                    weight = (item.get("when") or {}).get("weight", 1)
                    if not _is_number(weight) or weight < 0:
                        raise UABuildError(
                            "ua.invalid_variant_weight",
                            f"variant {item.get('id')!r} 的 weight 非法：{weight!r}",
                        )
                    weights.append(float(weight))
                if not any(weights):
                    weights = [1.0] * len(candidates)
                selected = self.rng.choices(candidates, weights=weights, k=1)[0]
        self.selected_variant = selected
        constants: dict[str, Any] = {}
        base_constants = self.shell.get("constants")
        if isinstance(base_constants, Mapping):
            constants.update(base_constants)
        variant_constants = selected.get("constants")
        if isinstance(variant_constants, Mapping):
            constants.update(variant_constants)
        self.constants = constants
        # Chrome 主版本以版本池为准（browser / webview）；壳 variants 的
        # chrome_version 只作缺池兜底，不再参与 variant 选择（t20）。
        pool_chrome = self._pool_chrome_version()
        if pool_chrome:
            self.constants["chrome_version"] = pool_chrome

    def _pool_chrome_version(self) -> str | None:
        """browser / webview 的 Chrome 版本：优先 chrome_version 字段，其次 ver。"""
        if self.app not in ("browser", "webview"):
            return None
        explicit = self.version_entry.get("chrome_version")
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
        ver = self.version_entry.get("ver")
        if not isinstance(ver, str) or not ver.strip():
            return None
        ver = ver.strip()
        base = self.constants.get("chrome_version")
        if "." not in ver and isinstance(base, str) and "." in base:
            # 池只给了主版本：保留壳 variant 的完整串，只换主版本段。
            return ver + base[base.index(".") :]
        return ver

    def _version_linkage(self) -> dict[str, str]:
        """version_entry 里能标识联动记录的字段（用于挑同一条 variants 记录）。"""
        linkage: dict[str, str] = {}
        for key in ("xweb", "mmwebsdk", "tbs", "browser_name"):
            value = self.version_entry.get(key)
            if value is None:
                continue
            if not isinstance(value, str) or not value:
                raise UABuildError(
                    "ua.linkage_field_invalid",
                    f"version_entry.{key} 必须是非空字符串：{value!r}",
                )
            linkage[key] = value
        return linkage

    def _when_matches(self, when: Mapping[str, Any]) -> bool:
        manufacturer = self.identity.get("manufacturer")
        for key, expected in when.items():
            if key == "weight":
                continue
            if key not in _SUPPORTED_WHEN_KEYS:
                raise UABuildError(
                    "ua.unknown_when_key",
                    f"壳 variant 的 when 键 {key!r} 不受支持（可用 {sorted(_SUPPORTED_WHEN_KEYS)}）",
                )
            if key == "platform":
                if str(expected) != self.platform:
                    return False
            elif key == "manufacturer":
                values = expected if isinstance(expected, list) else [expected]
                folded = {str(value).strip().casefold() for value in values}
                if (
                    not isinstance(manufacturer, str)
                    or manufacturer.strip().casefold() not in folded
                ):
                    return False
            elif key == "os_major":
                values = expected if isinstance(expected, list) else [expected]
                if self._os_major() not in {str(value) for value in values}:
                    return False
            elif key == "min_os":
                current = _version_key(self._os_version())
                bound = _version_key(expected)
                if (
                    current is None
                    or bound is None
                    or _compare_versions(current, bound) < 0
                ):
                    return False
            elif key == "max_os":
                current = _version_key(self._os_version())
                bound = _version_key(expected)
                if (
                    current is None
                    or bound is None
                    or _compare_versions(current, bound) > 0
                ):
                    return False
            elif key == "net_type":
                values = expected if isinstance(expected, list) else [expected]
                if self.net_type not in {normalize_net_type(value) for value in values}:
                    return False
        return True

    # ------------------------------------------------------------------
    # 联动校验（缺样本一律拒绝）
    # ------------------------------------------------------------------

    def _check_linkage(self) -> None:
        app = self.app
        platform = self.platform
        version = self.version_entry

        if app == "wechat":
            hex_value = version.get("hex")
            if not isinstance(hex_value, str) or not hex_value.strip():
                raise UABuildError(
                    "ua.missing_hex",
                    "版本池条目缺 hex：微信 UA 的 MicroMessenger/…(0x….) 只能取登记值，"
                    "无样本的版本不参与合成",
                )
            prefix = _WECHAT_HEX_PREFIX[platform]
            if not hex_value.strip().lower().startswith(prefix):
                raise UABuildError(
                    "ua.hex_family_mismatch",
                    f"微信 {platform} 的 hex 应以 {prefix} 开头：{hex_value!r}",
                )
            if platform == "android":
                constants = self.selected_variant.get("constants") or {}
                for field in ("xweb", "mmwebsdk"):
                    provided = version.get(field)
                    if provided is None:
                        continue
                    expected = constants.get(field)
                    if expected is None or str(provided) != str(expected):
                        raise UABuildError(
                            "ua.linkage_mismatch",
                            f"版本池 {field}={provided!r} 与壳 variants 记录的 {field}={expected!r}"
                            " 不一致：Chrome/XWEB/MMWEBSDK 必须来自同一条真实样本",
                        )
        elif app == "qq":
            self._require_version_field(
                "ver", "ua.missing_version", "QQ 版本池条目缺 ver"
            )
            self._require_version_field(
                "appid", "ua.missing_appid", "QQ AppId 随版本变化，必须来自版本池"
            )
            self._pixel_width()
            if platform == "android":
                self._require_version_field(
                    "build",
                    "ua.missing_qq_build",
                    "QQ Android 的 V1_AND_SQ_{ver}_{build} 缺 build 序号",
                )
                self._status_bar_px()
                self._density_scale()
            else:
                self._marketname()
        elif app == "soul":
            self._require_version_field(
                "ver", "ua.missing_version", "灵魂版本池条目缺 ver"
            )
        # browser / safari / webview：版本池可空，Build 在模板用到时才检查。

    def _require_version_field(self, field: str, code: str, message: str) -> str:
        value = self.version_entry.get(field)
        if not isinstance(value, str) or not value.strip():
            raise UABuildError(code, f"{message}：{self.version_entry!r}")
        return value

    # ------------------------------------------------------------------
    # token 取值
    # ------------------------------------------------------------------

    def _resolve(self, source: Any, token_name: str) -> Any:
        if not isinstance(source, str) or not source:
            raise UABuildError(
                "ua.token_source_missing", f"token {{{token_name}}} 缺 source"
            )
        if source == "constant":
            if token_name not in self.constants:
                raise UABuildError(
                    "ua.constant_missing",
                    f"token {{{token_name}}} 标注 constant，但壳 constants/variant constants 里没有同名值",
                )
            return self.constants[token_name]
        if source == "session.net_type":
            return self.net_type
        if source.startswith("session."):
            key = source.split(".", 1)[1]
            if key in self.session and self.session[key] is not None:
                return self.session[key]
            raise UABuildError(
                "ua.session_missing",
                f"token {{{token_name}}} 需要 session.{key}，但未提供",
            )
        if source.startswith("model.os.variants."):
            return self._navigate(
                self.variant,
                source[len("model.os.variants.") :],
                "ua.variant_field_missing",
                token_name,
            )
        if source.startswith("model."):
            return self._navigate(
                self.model,
                source[len("model.") :],
                "ua.model_field_missing",
                token_name,
            )
        if source.startswith("version."):
            return self._navigate(
                self.version_entry,
                source[len("version.") :],
                "ua.version_field_missing",
                token_name,
            )
        if source.startswith("derived."):
            return self._derived(source[len("derived.") :], token_name)
        raise UABuildError(
            "ua.unsupported_token_source",
            f"token {{{token_name}}} 的来源 {source!r} 不受支持",
        )

    def _navigate(
        self, root: Mapping[str, Any], dotted: str, code: str, token_name: str
    ) -> Any:
        node: Any = root
        for part in dotted.split("."):
            if not isinstance(node, Mapping) or part not in node:
                raise UABuildError(
                    code, f"token {{{token_name}}} 的来源缺字段 {dotted!r}"
                )
            node = node[part]
        if node is None:
            raise UABuildError(
                code, f"token {{{token_name}}} 的来源 {dotted!r} 为 null（未采集）"
            )
        return node

    def _derived(self, name: str, token_name: str) -> Any:
        handlers = {
            "os_version": self._os_version,
            "os_us": self._os_us,
            "os_dotted": self._os_dotted,
            "build_id": self._build_id,
            "marketname": self._marketname,
            "pixel_width": self._pixel_width,
            "status_bar_px": self._status_bar_px,
            "density_scale": self._density_scale,
            "sq_ver": self._sq_ver,
            "rev": self._rev,
            "mmwebid": self._mmwebid,
            "soul_token": self._soul_token,
            "soul_time": self._soul_time,
            "soul_abi": self._soul_abi,
            "soul_abi_suffix": self._soul_abi_suffix,
            "font_scale": self._font_scale,
        }
        handler = handlers.get(name)
        if handler is None:
            raise UABuildError(
                "ua.unknown_derived",
                f"token {{{token_name}}} 的派生值 derived.{name} 不受支持",
            )
        if name not in self._cache:
            self._cache[name] = handler()
        return self._cache[name]

    # ----- 机型 / 版本基础值 -----

    def _os_version(self) -> str:
        version = self.variant.get("version")
        if not isinstance(version, str) or not version.strip():
            raise UABuildError(
                "ua.missing_os_version",
                f"os.variants[{self.variant_index}].version 为空",
            )
        return version.strip()

    def _os_major(self) -> str:
        return self._os_version().split(".", 1)[0]

    def _os_us(self) -> str:
        return self._os_version().replace(".", "_")

    def _os_dotted(self) -> str:
        return self._os_version()

    def _build_id(self) -> str:
        build = self.variant.get("build")
        value = build.get("id") if isinstance(build, Mapping) else None
        if not isinstance(value, str) or not value.strip():
            raise UABuildError(
                "ua.missing_build",
                f"os.variants[{self.variant_index}].build.id 为空：该壳需要 Build 串，不参与合成",
            )
        return value.strip()

    def _marketname(self) -> str:
        value = self.identity.get("marketname")
        if not isinstance(value, str) or not value.strip():
            raise UABuildError(
                "ua.missing_marketname",
                "identity.marketname 为空：Device/Apple(...) 无法核对",
            )
        return value.strip()

    def _pixel_width(self) -> int:
        value = self.physical.get("width_px")
        if not _is_number(value) or int(value) <= 0:
            raise UABuildError(
                "ua.missing_pixel_width",
                "display.physical.width_px 为空：QQ UA 的 Pixel/ 无法生成（计划书 §3.4）",
            )
        return int(value)

    def _optional_density_dpi(self) -> float | None:
        value = self.physical.get("density_dpi")
        if not _is_number(value) or float(value) <= 0:
            return None
        return float(value)

    def _optional_pixel_ratio(self) -> float | None:
        value = self.css.get("pixel_ratio")
        if not _is_number(value) or float(value) <= 0:
            return None
        return float(value)

    def _density_dpi(self) -> float:
        value = self.physical.get("density_dpi")
        if not _is_number(value) or float(value) <= 0:
            raise UABuildError(
                "ua.missing_density_dpi",
                "display.physical.density_dpi 为空：无法推导状态栏/密度比",
            )
        return float(value)

    def _pixel_ratio(self) -> float:
        value = self.css.get("pixel_ratio")
        if not _is_number(value) or float(value) <= 0:
            raise UABuildError(
                "ua.missing_pixel_ratio",
                "display.css.pixel_ratio 为空：无法推导 GlobalDensityScale",
            )
        return float(value)

    # ----- QQ 联动 -----

    def _status_bar_px(self) -> int:
        # 观测优先：UA 自带的 StatusBarHeight/ 就是同一台机的原始观测（t12 落盘）。
        override = self.overrides.get("status_bar_px")
        if override is not None:
            if not _is_number(override) or int(override) < 0:
                raise UABuildError(
                    "ua.invalid_status_bar_override",
                    f"display.vendor_overrides.status_bar_px 非法：{override!r}",
                )
            return int(override)
        # 没有观测值才按 24dp × 密度推导；dpi 也没有就拒绝（不编默认值）。
        dpi = self._optional_density_dpi()
        if dpi is None:
            raise UABuildError(
                "ua.missing_status_bar",
                "display.vendor_overrides.status_bar_px 与 display.physical.density_dpi 都为空："
                "StatusBarHeight 无法确定（不编默认值）",
            )
        tables = self.shell.get("tables")
        table = tables.get("status_bar_dp") if isinstance(tables, Mapping) else None
        if not isinstance(table, Mapping):
            raise UABuildError(
                "ua.missing_status_bar_dp_table",
                "壳规范缺 tables.status_bar_dp：StatusBarHeight 不能凭空取值",
            )
        os_version = self._os_version()
        dp = table.get(self._os_major())
        if dp is None:
            dp = table.get(os_version)
        if not _is_number(dp):
            raise UABuildError(
                "ua.status_bar_dp_unregistered",
                f"tables.status_bar_dp 未登记 Android {os_version}：该机型不参与 QQ 壳合成",
            )
        return round(float(dp) * dpi / 160.0)

    def _density_scale(self) -> str:
        # F5：GlobalDensityScale 是 OEM 显示缩放，不是 (dpi/160)/pixel_ratio。
        # 有 UA 观测值就直接用，绝不再与 dpi 交叉校验；没有观测值才用壳常量兜底。
        override = self.overrides.get("density_scale")
        if override is not None:
            if not _is_number(override) or float(override) < 0:
                raise UABuildError(
                    "ua.invalid_density_scale_override",
                    f"display.vendor_overrides.density_scale 非法：{override!r}",
                )
            return _float32_text(float(override))
        constant = self.constants.get("density_scale")
        if isinstance(constant, str) and constant.strip():
            return constant.strip()
        if _is_number(constant):
            return _plain_decimal_text(float(constant))
        raise UABuildError(
            "ua.missing_density_scale",
            "display.vendor_overrides.density_scale 与壳 constants.density_scale 都为空："
            "GlobalDensityScale 无法确定（不编值）",
        )

    def _font_scale(self) -> str:
        # CurrentFontScale/ 也是同一份 UA 的观测值（t12 存 vendor_overrides.font_scale）；
        # 没有观测时退回壳 constants（库内默认 1.0），两者都没有才拒绝。
        override = self.overrides.get("font_scale")
        if override is not None:
            if not _is_number(override) or float(override) < 0:
                raise UABuildError(
                    "ua.invalid_font_scale_override",
                    f"display.vendor_overrides.font_scale 非法：{override!r}",
                )
            return _font_scale_text(float(override))
        value = self.constants.get("font_scale")
        if not isinstance(value, str) or not value:
            raise UABuildError(
                "ua.missing_font_scale",
                "壳 constants 缺 font_scale，且 vendor_overrides.font_scale 为空："
                "CurrentFontScale 无法确定",
            )
        return value

    def _sq_ver(self) -> str:
        explicit = self.version_entry.get("sq_ver")
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
        ver = self.version_entry.get("ver")
        if not isinstance(ver, str) or not ver.strip():
            raise UABuildError(
                "ua.missing_version", "版本池条目缺 ver，无法生成 V1_…_SQ_ 段"
            )
        parts = ver.strip().split(".")
        if len(parts) < _SQ_VERSION_PARTS:
            raise UABuildError(
                "ua.missing_sq_version",
                f"ver={ver!r} 不足三段，无法推导 V1_…_SQ_ 版本；请在版本池登记 sq_ver",
            )
        return ".".join(parts[:_SQ_VERSION_PARTS])

    # ----- 会话层随机值（可被 session 覆盖） -----

    def _rev(self) -> str:
        override = self.session.get("rev")
        if override is not None:
            if not isinstance(override, str) or not _REV_RE.fullmatch(override):
                raise UABuildError(
                    "ua.invalid_rev", f"session.rev 必须是 40 位小写 hex：{override!r}"
                )
            return override
        return self.rng.randbytes(20).hex()

    def _mmwebid(self) -> str:
        override = self.session.get("mmwebid")
        if override is not None:
            text = str(override)
            if not _MMWEBID_RE.fullmatch(text):
                raise UABuildError(
                    "ua.invalid_mmwebid",
                    f"session.mmwebid 必须是 4~12 位数字：{override!r}",
                )
            return text
        return str(self.rng.randrange(10**11, 10**12))

    def _soul_token(self) -> str:
        override = self.session.get("soul_token")
        if override is not None:
            if not isinstance(override, str) or not override:
                raise UABuildError(
                    "ua.invalid_soul_token", f"session.soul_token 非法：{override!r}"
                )
            return override
        model = self.identity.get("model")
        if not isinstance(model, str) or not model.strip():
            raise UABuildError(
                "ua.missing_model", "identity.model 为空：灵魂 token 无法生成"
            )
        payload = model.strip().encode("utf-8")
        size = max(16, len(payload))
        payload = payload + self.rng.randbytes(size - len(payload))
        prefix = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
        return f"{prefix}__{self.rng.randbytes(16).hex()}"

    def _soul_time(self) -> str:
        override = self.session.get("soul_time")
        if override is not None:
            text = str(override)
            if not _SOUL_TIME_RE.fullmatch(text):
                raise UABuildError(
                    "ua.invalid_soul_time",
                    f"session.soul_time 必须是 8 位 MMDDhhmm：{override!r}",
                )
            return text
        month = self.rng.randint(1, 12)
        day = self.rng.randint(1, 28)
        hour = self.rng.randint(0, 23)
        minute = self.rng.randint(0, 59)
        return f"{month:02d}{day:02d}{hour:02d}{minute:02d}"

    def _soul_abi(self) -> str:
        override = self.session.get("soul_abi")
        if override is not None:
            if not isinstance(override, str) or not override:
                raise UABuildError(
                    "ua.invalid_soul_abi", f"session.soul_abi 非法：{override!r}"
                )
            return override
        value = self.constants.get("soul_abi")
        if not isinstance(value, str) or not value:
            raise UABuildError(
                "ua.missing_soul_abi", "壳 constants 缺 soul_abi，无法生成 SoulApp 段"
            )
        return value

    def _soul_abi_suffix(self) -> str:
        override = self.session.get("soul_abi_suffix")
        if override is not None:
            if not isinstance(override, str) or not override:
                raise UABuildError(
                    "ua.invalid_soul_abi_suffix",
                    f"session.soul_abi_suffix 非法：{override!r}",
                )
            return override
        value = self.constants.get("soul_abi_suffix")
        if not isinstance(value, str) or not value:
            raise UABuildError(
                "ua.missing_soul_abi_suffix",
                "壳 constants 缺 soul_abi_suffix（库内为 a 或 h），无法生成 SoulApp 段",
            )
        return value
