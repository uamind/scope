"""A4 / A8 反例集：计划书 §七 不变量与 §五 版本联动的负向用例（S9 验收交付）。

计划书：docs/plans/2026-11-25-kunkun-device-spec-registry-plan.md

验收口径：

* A4「§七 全部规则在样例库上通过；故意构造的 8 个反例全部被拦（含 Pixel/ 不匹配、
  DPR 不在桶内、SoC↔GPU 不符）」——正向侧由 tests/test_spec_registry.py 证明，
  本文件负责反例侧：每个反例都必须被拦，且 Issue 的 code 与 path 可定位；
* A8「Android 9 + Chrome/148（真实表 chrome_max=143，须被 ua.chrome_above_max_sdk 拦下）、
  Android 16 + Chrome/120（下限）、H* Build 配 AOSP 厂商」——见 test_reject_04_*、
  test_reject_04b/04c 与 test_reject_05_*。

写法约定（改动前先读）：

1. 每个用例都从正向样例（specs/models/sample.*.jsonl、本文件的版本/壳夹具）深拷贝，
   只改一处，保证「拦住它的原因」就是这一处；反例起点干净由
   test_baseline_fixtures_are_clean 单独钉住；
2. 断言统一走 _expect()：code 精确命中、path 精确匹配、message 非空；失败时把该次校验
   的全部 Issue 逐条打印，不必再跑一遍才知道为什么红；
3. 需要查表的规则（DPR 密度桶 / SoC↔GPU / Build 前缀族 / Chrome 下限）显式注入本文件的
   REGISTRIES 夹具；缺表即跳过，由 test_table_rules_skip_without_registries 钉住
   ——不拿代码常量冒充采集数据，也不补默认值（硬约束②）。

反例清单（A4/A8 要求的 10 条，一条一个用例）：

| # | 反例 | 触发点 | 期望 code |
|---|---|---|---|
| ① | Pixel/ 与物理宽不匹配 | UA Pixel/1080 vs width_px=1220 | ua.pixel_width_mismatch |
| ② | DPR 不在密度桶 | 420dpi / pixel_ratio 2.625 | display.dpr_not_in_bucket |
| ③ | SoC 与 GPU renderer 不符 | Snapdragon 8 Gen 3 + Mali | webgl.renderer_not_in_soc_gpu |
| ④ | Chrome 低于该 Android 版本下限 | Android 16 + Chrome/120 | ua.chrome_below_min_sdk |
| ⑤ | H* Build 配 AOSP 厂商 | Xiaomi/15 + HP1A.… | os.build_prefix_mismatch |
| ⑥ | variant 版本不在 support 区间 | support 15–17 的机型塞 14 | os.variant_out_of_support |
| ⑦ | 同轮四个壳取不同 variant | 1,1,1,2 | round.variant_inconsistent |
| ⑧ | 桌面 UA 混入移动池 | Windows NT UA | ua.desktop_in_mobile_pool |
| ⑨ | variant 权重和不为 1 | 0.44+0.58+0.08 | os.variant_weight_sum |
| ⑩ | 缺 hex 的微信版本被合成 | pool[1] 无 hex | version.hex_missing |

F1 收口（t10）：t11 把 Chrome×Android 改成双向区间（Registries.chrome_range_for），t3 落
真实 specs/os/min_sdk_matrix.json（8.0.0 / 8.1.0 / 9 的 chrome_max=143，10–16 的
chrome_max=null）。所以「Android 10 + Chrome 148」是**合法组合**、不得再当反例；
A8 的反例改为「Android 9 + Chrome/148」。真实库（根 DeviceDataDecode.json 2,474 行）
端到端命中上限规则的行数 = 1 行（browser/android，Android 9，Chrome/144.0.7559.86，
MI 6X），见 test_real_library_chrome_upper_bound_is_one_row。
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from libs import spec_registry as sr

ROOT = Path(__file__).resolve().parents[1]
SPECS_ROOT = ROOT / "specs"
SAMPLE_ANDROID = SPECS_ROOT / "models" / "sample.android.jsonl"
SAMPLE_IOS = SPECS_ROOT / "models" / "sample.ios.jsonl"

XIAOMI_ID = "android:xiaomi:24117rk2cc"
IPHONE_ID = "ios:apple:iphone-15-pro"

#: §七 不变量依赖的查表夹具。
#: Build 前缀族按计划书 §3.2 的示例取 AP(15) / BP(16)——§3.3 的「AOSP T/U/V/B」与真实
#: Android 15 以 AP 开头的 Build 串冲突，S1 已把该冲突上报；数据表决定前缀，校验器只查表。
REGISTRIES = sr.Registries(
    sdk_map={"9": 28, "10": 29, "12": 31, "13": 33, "14": 34, "15": 35, "16": 36},
    build_prefix_family={
        "Xiaomi": {"15": ["AP"], "16": ["BP"]},
        "HUAWEI": {"13": ["H"], "14": ["H"]},
    },
    # Chrome 区间：dict = {chrome_min, chrome_max}（t11 双向判定）；数字 = 旧下限形态。
    min_sdk_matrix={
        "9": {"chrome_min": 69, "chrome_max": 143},
        "10": {"chrome_min": 84, "chrome_max": None},
        "16": {"chrome_min": 130},
    },
    density_buckets={
        "120": 0.75,
        "160": 1.0,
        "213": 1.33,
        "240": 1.5,
        "320": 2.0,
        "480": 3.0,
        "560": 3.5,
        "640": 4.0,
    },
    soc_gpu={
        "Snapdragon 8 Gen 3": ["Adreno (TM) 750"],
        "Kirin 9000S": ["Maleoon 910"],
        "A17 Pro": ["Apple GPU"],
    },
)

#: 微信 Android（无 Pixel/ 段）：Android 16 + Chrome/146，与样机自洽。
WECHAT_ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 16; 24117RK2CC Build/BP2A.250605.015; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/146.0.7680.178 "
    "Mobile Safari/537.36 XWEB/1460093 MMWEBSDK/20260502 "
    "MicroMessenger/8.0.74.3120(0x28004A36) NetType/WIFI ABI/arm64"
)

#: QQ Android：带 Pixel/1220（== display.physical.width_px），用于 ① 的起点。
QQ_ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 16; 24117RK2CC Build/BP2A.250605.015; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/146.0.7680.178 "
    "Mobile Safari/537.36 MQQBrowser/6.2 TBS/047501 QQ/9.2.27.31300 NetType/WIFI "
    "Pixel/1220 StatusBarHeight/72 CurrentFontScale/1.0"
)

#: QQ iPhone：带 Device/Apple(iPhone 15 Pro)（== identity.marketname）。
QQ_IOS_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Mobile/15E148 QQ/9.2.27 V1_IPH_SQ_9.2.27_1_APP_A "
    "Pixel/1179 Device/Apple(iPhone 15 Pro) NetType/WIFI"
)

#: 桌面 UA（桌面不混入，计划书 §七）。
DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/146.0.0.0 Safari/537.36"
)

#: 版本池正向夹具（计划书 §五 示例：四元组完整、占比合计 1）。
VERSION_DOC: dict[str, Any] = {
    "schema_version": 1,
    "app": "wechat",
    "android": {
        "pool": [
            {
                "ver": "8.0.74.3120",
                "hex": "0x28004A36",
                "xweb": "1460093",
                "mmwebsdk": "20260502",
            },
            {
                "ver": "8.0.73.3060",
                "hex": "0x28004836",
                "xweb": "1430089",
                "mmwebsdk": "20260101",
            },
        ],
        "ratio": {"8.0.74.3120": 0.62, "8.0.73.3060": 0.38},
        "rev_policy": "unique-per-device",
        "abi": ["arm64"],
    },
}

#: 壳文法正向夹具（模板槽位与 tokens 一一对应）。
SHELL_DOC: dict[str, Any] = {
    "id": "wechat.android",
    "app": "wechat",
    "platform": "android",
    "template": (
        "Mozilla/5.0 (Linux; Android {os_version}; {model}) Chrome/{chrome_version}"
    ),
    "tokens": {
        "os_version": {"source": "model.os.variants.version", "required": True},
        "model": {"source": "model.identity.model", "required": True},
        "chrome_version": {"source": "version.chrome_version", "required": True},
    },
}

#: 一轮取样的正向夹具：同一 device_id 的四个壳共用 os.variants[1]。
GOOD_PICKS: list[dict[str, Any]] = [
    {
        "device_id": "dev-0001",
        "model_id": XIAOMI_ID,
        "variant_index": 1,
        "shell": shell,
    }
    for shell in ("wechat", "qq", "soul", "browser")
]


# ---------------------------------------------------------------------------
# 夹具与断言辅助
# ---------------------------------------------------------------------------


def _sample(model_id: str) -> dict[str, Any]:
    """按 id 取 specs/models/sample.*.jsonl 的样例记录（反例的干净起点）。"""
    for path in (SAMPLE_ANDROID, SAMPLE_IOS):
        for record in sr.read_jsonl(path):
            if record["id"] == model_id:
                return record
    raise AssertionError(f"样例库缺少 {model_id}")


XIAOMI = _sample(XIAOMI_ID)
HUAWEI = _sample("android:huawei:aln-al00")
IPHONE = _sample(IPHONE_ID)


def _patched(record: dict[str, Any], *path: str | int, value: Any) -> dict[str, Any]:
    """深拷贝后按路径改一处，其余字段保持不变（反例只允许有一个错）。"""
    clone = copy.deepcopy(record)
    node: Any = clone
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return clone


def _render(issues: list[sr.Issue]) -> str:
    if not issues:
        return "    （没有任何 Issue：反例没有被拦住）"
    return "\n".join(
        f"    - [{issue.level}] {issue.code} @ {issue.path}: {issue.message}"
        for issue in issues
    )


def _expect(
    issues: list[sr.Issue],
    code: str,
    *,
    level: str | None = "error",
    path: str | None = None,
) -> sr.Issue:
    """断言 code 命中、path 精确匹配、message 可读；失败时打印全部 Issue。"""
    matched = [issue for issue in issues if issue.code == code]
    assert matched, (
        f"反例未被拦：期望 Issue code={code!r}，实际 {len(issues)} 条 Issue：\n"
        f"{_render(issues)}"
    )
    if path is not None:
        assert any(issue.path == path for issue in matched), (
            f"{code} 的 path 应为 {path!r}，实际 {[i.path for i in matched]!r}\n"
            f"全部 Issue：\n{_render(issues)}"
        )
    if level is not None:
        levels = {issue.level for issue in matched}
        assert level in levels, (
            f"{code} 的严重度应为 {level!r}，实际 {sorted(levels)!r}\n{_render(issues)}"
        )
    for issue in matched:
        assert issue.path.startswith("$"), (
            f"{code} 的 path 不是 JSONPath 风格：{issue.path!r}"
        )
        assert issue.message.strip(), f"{code} 缺少可读原因（message 为空）"
    return matched[0]


def _expect_absent(issues: list[sr.Issue], code: str) -> None:
    """断言某个 code 没被误触发（反例只应命中该命中的那一条）。"""
    assert all(issue.code != code for issue in issues), (
        f"不该出现的 Issue：{code}\n{_render(issues)}"
    )


# ---------------------------------------------------------------------------
# 一、A4 / A8 要求的 10 个反例（一条一个用例）
# ---------------------------------------------------------------------------


def test_reject_01_pixel_width_mismatch():
    """① UA 的 Pixel/ 与 display.physical.width_px 不一致 → ua.pixel_width_mismatch。"""
    ua = QQ_ANDROID_UA.replace("Pixel/1220", "Pixel/1080")
    issues = sr.validate_ua(XIAOMI, ua, registries=REGISTRIES)
    issue = _expect(issues, "ua.pixel_width_mismatch", path="$")
    assert "1080" in issue.message and "1220" in issue.message


def test_reject_02_dpr_not_in_density_bucket():
    """② pixel_ratio 不在密度桶（420dpi/2.625：dpi/160 自洽，但不属于任何桶）。"""
    record = _patched(
        XIAOMI,
        "display",
        "physical",
        value={"width_px": 1068, "height_px": 2373, "density_dpi": 420},
    )
    record = _patched(
        record,
        "display",
        "css",
        value={"width": 407, "height": 904, "pixel_ratio": 2.625},
    )
    issues = sr.validate_model(record, registries=REGISTRIES)
    issue = _expect(
        issues, "display.dpr_not_in_bucket", path="$.display.css.pixel_ratio"
    )
    assert "2.625" in issue.message
    # dpi/160=2.625 与 DPR 一致，只该撞密度桶，不该连带 dpi 偏差
    _expect_absent(issues, "display.dpr_dpi_mismatch")


def test_reject_03_soc_gpu_renderer_mismatch():
    """③ webgl.renderer 不在 soc_gpu[chipset] 白名单 → webgl.renderer_not_in_soc_gpu。"""
    record = _patched(XIAOMI, "webgl", "renderer", value="Mali-G715 Immortalis MC11")
    issues = sr.validate_model(record, registries=REGISTRIES)
    _expect(issues, "webgl.renderer_not_in_soc_gpu", path="$.webgl.renderer")


def test_reject_04_chrome_below_min_sdk():
    """④ Chrome 低于 min_sdk_matrix 的下限（Android 16 → 130，UA 用 120）。"""
    ua = WECHAT_ANDROID_UA.replace("Chrome/146.0.7680.178", "Chrome/120.0.6099.144")
    issues = sr.validate_ua(XIAOMI, ua, registries=REGISTRIES)
    issue = _expect(issues, "ua.chrome_below_min_sdk", path="$")
    assert "120" in issue.message and "130" in issue.message


def _android_model(version: str, sdk_int: int, support: tuple[str, str]) -> dict:
    """把华为样例改成指定 Android 大版本的干净机型（Android 9/10 反例与反证共用）。"""
    record = _patched(
        HUAWEI,
        "os",
        "support",
        value={"min_version": support[0], "max_version": support[1]},
    )
    return _patched(
        record,
        "os",
        "variants",
        0,
        value={
            "version": version,
            "sdk_int": sdk_int,
            "weight": 0.2,
            "build": {
                "id": None,
                "incremental": None,
                "security_patch": None,
                "fingerprint": None,
            },
        },
    )


def test_reject_04b_android9_chrome148_hits_upper_bound():
    """④b A8 的正确反例：Android 9 + Chrome/148 撞 chrome_max=143 → ua.chrome_above_max_sdk。"""
    record = _android_model("9", 28, ("9", "10"))
    ua = (
        "Mozilla/5.0 (Linux; Android 9; MI 6X Build/PKQ1.180904.001) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.7778.100 "
        "Mobile Safari/537.36"
    )
    issue = _expect(
        sr.validate_ua(record, ua, registries=REGISTRIES),
        "ua.chrome_above_max_sdk",
        path="$",
    )
    assert "143" in issue.message

    # 真实查表端到端：specs/os/min_sdk_matrix.json 下同一条 UA 同样被拦
    real = sr.load_registries()
    assert real.chrome_range_for("9") == (69, 143)
    _expect(
        sr.validate_ua(record, ua, registries=real),
        "ua.chrome_above_max_sdk",
        path="$",
    )


def test_reject_04c_android10_chrome148_is_legal():
    """④c 反证：「Android 10 + Chrome 148」是合法组合（chrome_max=null），不得再当反例。"""
    record = _android_model("10", 29, ("10", "11"))
    ua = (
        "Mozilla/5.0 (Linux; Android 10; SM-G973F Build/QP1A.190711.020; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/148.0.7778.100 "
        "Mobile Safari/537.36 MicroMessenger/8.0.50"
    )
    assert sr.validate_ua(record, ua, registries=REGISTRIES) == []

    real = sr.load_registries()
    assert real.chrome_range_for("10") == (84, None)
    assert sr.validate_ua(record, ua, registries=real) == []


def test_reject_05_h_build_with_aosp_vendor():
    """⑤ H* Build 配 AOSP 厂商（Xiaomi/15 的真实前缀族只有 A）→ os.build_prefix_mismatch。"""
    record = _patched(
        XIAOMI, "os", "variants", 0, "build", "id", value="HP1A.250301.001"
    )
    issues = sr.validate_model(record, registries=REGISTRIES)
    issue = _expect(
        issues, "os.build_prefix_mismatch", path="$.os.variants[0].build.id"
    )
    assert "HP1A.250301.001" in issue.message

    # 真实表（specs/os/build_prefix_family.json）同样拦：S3b 落表后 F2 的 Build 前缀检查已生效
    real = sr.load_registries()
    assert real.prefixes_for("Xiaomi", "15") == ("A",)
    _expect(
        sr.validate_model(record, registries=real),
        "os.build_prefix_mismatch",
        path="$.os.variants[0].build.id",
    )


def test_reject_06_variant_out_of_support():
    """⑥ variant 版本不在 support 区间（15–17 的机型塞 14 / 18）→ os.variant_out_of_support。"""
    below = _patched(XIAOMI, "os", "variants", 2, "version", value="14")
    _expect(
        sr.validate_model(below, registries=REGISTRIES),
        "os.variant_out_of_support",
        path="$.os.variants[2].version",
    )
    above = _patched(XIAOMI, "os", "variants", 2, "version", value="18")
    _expect(
        sr.validate_model(above, registries=REGISTRIES),
        "os.variant_out_of_support",
        path="$.os.variants[2].version",
    )


def test_reject_07_round_takes_two_variants():
    """⑦ 同轮四个壳取了不同 os.variants[i] → round.variant_inconsistent。"""
    picks = [
        dict(pick, variant_index=index)
        for pick, index in zip(GOOD_PICKS, (1, 1, 1, 2), strict=True)
    ]
    issues = sr.validate_round(picks)
    _expect(issues, "round.variant_inconsistent", path="$[3]")


def test_reject_08_desktop_ua_in_mobile_pool():
    """⑧ 桌面 UA 混入移动池 → ua.desktop_in_mobile_pool（单机校验与机型挂样都拦）。"""
    _expect(
        sr.validate_ua(XIAOMI, DESKTOP_UA, registries=REGISTRIES),
        "ua.desktop_in_mobile_pool",
        path="$",
    )
    _expect(
        sr.validate_model(XIAOMI, registries=REGISTRIES, ua_samples=(DESKTOP_UA,)),
        "ua.desktop_in_mobile_pool",
        path="$.ua_samples[0]",
    )


def test_reject_09_variant_weight_sum_not_one():
    """⑨ variant 权重合计 ≠ 1（0.44+0.58+0.08=1.10）→ os.variant_weight_sum。"""
    record = _patched(XIAOMI, "os", "variants", 0, "weight", value=0.44)
    issues = sr.validate_model(record, registries=REGISTRIES)
    issue = _expect(issues, "os.variant_weight_sum", path="$.os.variants")
    assert "1.1" in issue.message


def test_reject_10_wechat_version_without_hex():
    """⑩ 缺 hex 的微信版本不得参与合成 → version.hex_missing（§五 规则 3，不猜码）。"""
    document = _patched(
        VERSION_DOC,
        "android",
        "pool",
        1,
        value={"ver": "8.0.73.3060", "xweb": "1430089", "mmwebsdk": "20260101"},
    )
    issues = sr.validate_version(document)
    issue = _expect(
        issues, "version.hex_missing", level="warning", path="$.android.pool[1].hex"
    )
    # 只描述「缺 hex、不参与合成」，不编造一个看起来对的码
    assert "0x" not in issue.message
    _expect_absent(issues, "version.linkage_missing")  # xweb/mmwebsdk 齐全，不该误报


# ---------------------------------------------------------------------------
# 二、§七 其余规则与 §五/壳/轮内一致性的反例（A4「全部规则」的负向镜像）
# ---------------------------------------------------------------------------


class _Case(NamedTuple):
    key: str  # pytest id：一眼看出撞的是哪条规则
    rule: str  # 计划书 §七 / §五 的不变量名（报告逐条对账用）
    code: str  # 期望的 Issue code
    path: str  # 期望的 Issue path（JSONPath）
    level: str  # 期望的严重度
    make: Callable[[], list[sr.Issue]]  # 返回该反例的校验结果


def _case(
    key: str,
    rule: str,
    code: str,
    path: str,
    make: Callable[[], list[sr.Issue]],
    level: str = "error",
) -> _Case:
    return _Case(key, rule, code, path, level, make)


EXTRA_CASES: tuple[_Case, ...] = (
    _case(
        "css-height-mismatch",
        "屏幕自洽（高）",
        "display.css_height_mismatch",
        "$.display.css",
        lambda: sr.validate_model(
            _patched(XIAOMI, "display", "css", "height", value=800),
            registries=REGISTRIES,
        ),
    ),
    _case(
        "tablet-tag-mismatch",
        "平板一致（form_factor ⇔ tags）",
        "display.tablet_tag_mismatch",
        "$.display.form_factor",
        lambda: sr.validate_model(
            _patched(XIAOMI, "display", "form_factor", value="tablet"),
            registries=REGISTRIES,
        ),
    ),
    _case(
        "tablet-diagonal-too-small",
        "平板一致（对角线 ≥ 7 英寸）",
        "display.tablet_diagonal_too_small",
        "$.display",
        lambda: sr.validate_model(
            _patched(
                _patched(XIAOMI, "display", "form_factor", value="tablet"),
                "tags",
                value=["tablet"],
            ),
            registries=REGISTRIES,
        ),
    ),
    _case(
        "phone-diagonal-too-large",
        "平板一致（phone 不得 ≥ 7 英寸）",
        "display.phone_diagonal_too_large",
        "$.display",
        lambda: sr.validate_model(
            _patched(
                _patched(
                    XIAOMI,
                    "display",
                    "physical",
                    value={"width_px": 1220, "height_px": 2712, "density_dpi": 320},
                ),
                "display",
                "css",
                value={"width": 610, "height": 1356, "pixel_ratio": 2.0},
            ),
            registries=REGISTRIES,
        ),
    ),
    _case(
        "sdk-unregistered",
        "系统版本合法（sdk_map 已登记）",
        "os.sdk_unregistered",
        "$.os.variants[2].sdk_int",
        lambda: sr.validate_model(
            _patched(XIAOMI, "os", "variants", 2, "sdk_int", value=37),
            registries=REGISTRIES,
        ),
    ),
    _case(
        "sdk-mismatch",
        "系统版本合法（sdk_int 与 sdk_map 一致）",
        "os.sdk_mismatch",
        "$.os.variants[0].sdk_int",
        lambda: sr.validate_model(
            _patched(XIAOMI, "os", "variants", 0, "sdk_int", value=34),
            registries=REGISTRIES,
        ),
    ),
    _case(
        "variant-duplicate",
        "系统版本合法（variant 不重复）",
        "os.variant_duplicate",
        "$.os.variants[2].version",
        lambda: sr.validate_model(
            _patched(XIAOMI, "os", "variants", 2, "version", value="16"),
            registries=REGISTRIES,
        ),
    ),
    _case(
        "apple-device-mismatch",
        "UA 与身份一致（Device/Apple）",
        "ua.device_apple_mismatch",
        "$",
        lambda: sr.validate_ua(
            IPHONE,
            QQ_IOS_UA.replace("iPhone 15 Pro", "iPhone 14 Pro"),
            registries=REGISTRIES,
        ),
    ),
    _case(
        "ua-os-version-not-in-variants",
        "系统版本合法（UA 版本 ∈ os.variants）",
        "ua.os_version_not_in_variants",
        "$",
        lambda: sr.validate_ua(
            XIAOMI,
            WECHAT_ANDROID_UA.replace("Android 16", "Android 14"),
            registries=REGISTRIES,
        ),
    ),
    _case(
        "pixel-without-spec",
        "UA 与身份一致（缺规格不猜）",
        "ua.pixel_without_spec",
        "$",
        lambda: sr.validate_ua(
            _patched(XIAOMI, "display", "physical", "width_px", value=None),
            "Mozilla/5.0 (Linux; Android 16) Chrome/146.0.7680.178 Pixel/1220",
            registries=REGISTRIES,
        ),
        level="warning",
    ),
    _case(
        "invalid-platform",
        "平台取值",
        "model.invalid_platform",
        "$.platform",
        lambda: sr.validate_model(
            _patched(XIAOMI, "platform", value="harmony"),
            registries=REGISTRIES,
        ),
    ),
    _case(
        "template-evidence-not-production",
        "证据等级（template 不进生产池）",
        "evidence.template_not_production",
        "$.evidence.level",
        lambda: sr.validate_model(
            _patched(XIAOMI, "evidence", "level", value="template"),
            registries=REGISTRIES,
        ),
        level="warning",
    ),
    _case(
        "version-ratio-sum",
        "版本占比合计为 1",
        "version.ratio_sum",
        "$.android.ratio",
        lambda: sr.validate_version(
            _patched(
                VERSION_DOC,
                "android",
                "ratio",
                value={"8.0.74.3120": 0.52, "8.0.73.3060": 0.38},
            )
        ),
    ),
    _case(
        "version-ratio-unknown",
        "版本占比键必须先登记四元组",
        "version.ratio_unknown",
        "$.android.ratio.8.0.99.0",
        lambda: sr.validate_version(
            _patched(
                VERSION_DOC,
                "android",
                "ratio",
                value={"8.0.74.3120": 0.62, "8.0.73.3060": 0.33, "8.0.99.0": 0.05},
            )
        ),
    ),
    _case(
        "version-duplicate",
        "版本不允许重复登记",
        "version.duplicate_version",
        "$.android.pool[1].ver",
        lambda: sr.validate_version(
            _patched(VERSION_DOC, "android", "pool", 1, "ver", value="8.0.74.3120")
        ),
    ),
    _case(
        "version-linkage-missing",
        "版本四元组整组切（缺 xweb 不参与合成）",
        "version.linkage_missing",
        "$.android.pool[0].xweb",
        lambda: sr.validate_version(
            _patched(
                VERSION_DOC,
                "android",
                "pool",
                0,
                value={
                    "ver": "8.0.74.3120",
                    "hex": "0x28004A36",
                    "mmwebsdk": "20260502",
                },
            )
        ),
        level="warning",
    ),
    _case(
        "version-app-invalid",
        "版本规范的 app 取值",
        "version.app_invalid",
        "$.app",
        lambda: sr.validate_version(_patched(VERSION_DOC, "app", value="weibo")),
    ),
    _case(
        "shell-token-undeclared",
        "壳模板槽位必须在 tokens 声明",
        "shell.token_undeclared",
        "$.tokens.pixel",
        lambda: sr.validate_shell(
            _patched(
                SHELL_DOC, "template", value=SHELL_DOC["template"] + " Pixel/{pixel}"
            )
        ),
    ),
    _case(
        "round-variant-missing",
        "轮内一致（variant_index 必填）",
        "round.variant_missing",
        "$[0].variant_index",
        lambda: sr.validate_round([{"device_id": "dev-0001", "model_id": XIAOMI_ID}]),
    ),
    _case(
        "round-device-id-missing",
        "轮内一致（device_id 必填）",
        "round.device_id_missing",
        "$[0].device_id",
        lambda: sr.validate_round([{"model_id": XIAOMI_ID, "variant_index": 1}]),
    ),
)


@pytest.mark.parametrize("case", EXTRA_CASES, ids=[item.key for item in EXTRA_CASES])
def test_reject_extra_invariant_violation(case: _Case):
    """§七 其余规则 / §五 版本联动 / 壳 / 轮内的反例：每条都必须被拦且可定位。"""
    issues = case.make()
    issue = _expect(issues, case.code, level=case.level, path=case.path)
    assert case.rule, f"{case.key} 未标注对应的不变量"
    assert issue.code == case.code


# ---------------------------------------------------------------------------
# 三、反例机件自身的不变量
# ---------------------------------------------------------------------------


def test_baseline_fixtures_are_clean():
    """反例的起点必须零 Issue，否则「被拦住」可能来自别的毛病。"""
    for record in (XIAOMI, HUAWEI, IPHONE):
        assert sr.validate_model(record, registries=REGISTRIES) == [], record["id"]
    assert sr.validate_ua(XIAOMI, WECHAT_ANDROID_UA, registries=REGISTRIES) == []
    assert sr.validate_ua(XIAOMI, QQ_ANDROID_UA, registries=REGISTRIES) == []
    assert sr.validate_ua(IPHONE, QQ_IOS_UA, registries=REGISTRIES) == []
    assert sr.validate_version(VERSION_DOC) == []
    assert sr.validate_shell(SHELL_DOC) == []
    assert sr.validate_round(GOOD_PICKS) == []


def test_patched_helper_only_touches_one_field():
    """_patched 只改目标一处：未改动的拷贝与原件相等（防夹具串味、防反例夹带第二个错）。"""
    clone = _patched(XIAOMI, "display", "css", "height", value=800)
    assert clone != XIAOMI
    assert XIAOMI["display"]["css"]["height"] == 904  # 原件未被改
    assert _patched(XIAOMI, "display", "css", "height", value=904) == XIAOMI


def test_negative_findings_are_deterministic():
    """同一反例两次校验逐项相同且按 sort_key 有序：报告与复现命令给出一致结论。"""
    probes: tuple[Callable[[], list[sr.Issue]], ...] = (
        lambda: sr.validate_model(
            _patched(XIAOMI, "os", "variants", 0, "weight", value=0.44),
            registries=REGISTRIES,
        ),
        lambda: sr.validate_model(
            _patched(XIAOMI, "webgl", "renderer", value="Mali-G715"),
            registries=REGISTRIES,
        ),
        lambda: sr.validate_ua(
            XIAOMI,
            QQ_ANDROID_UA.replace("Pixel/1220", "Pixel/1080"),
            registries=REGISTRIES,
        ),
        lambda: sr.validate_version(_patched(VERSION_DOC, "app", value="weibo")),
        lambda: sr.validate_round(
            [
                dict(pick, variant_index=index)
                for pick, index in zip(GOOD_PICKS, (1, 1, 1, 2), strict=True)
            ]
        ),
    )
    for probe in probes:
        first, second = probe(), probe()
        assert first, "反例应至少产出一条 Issue"
        assert first == second
        assert first == sorted(first, key=sr.issue_sort_key)


def test_table_rules_skip_without_registries():
    """没有查表文件就不判：不拿代码常量冒充采集数据（硬约束②，A6 的同一条原则）。"""
    dpr_record = _patched(
        XIAOMI,
        "display",
        "physical",
        value={"width_px": 1068, "height_px": 2373, "density_dpi": 420},
    )
    dpr_record = _patched(
        dpr_record,
        "display",
        "css",
        value={"width": 407, "height": 904, "pixel_ratio": 2.625},
    )
    gpu_record = _patched(
        XIAOMI, "webgl", "renderer", value="Mali-G715 Immortalis MC11"
    )
    build_record = _patched(
        XIAOMI, "os", "variants", 0, "build", "id", value="HP1A.250301.001"
    )
    chrome_ua = WECHAT_ANDROID_UA.replace(
        "Chrome/146.0.7680.178", "Chrome/120.0.6099.144"
    )

    # 缺表：跳过，零 Issue（该机型仍可进池，只是这轮没判这条不变量）
    assert sr.validate_model(dpr_record) == []
    assert sr.validate_model(gpu_record) == []
    assert sr.validate_model(build_record) == []
    assert sr.validate_ua(XIAOMI, chrome_ua) == []

    # 注表：同一份反例立刻被拦，证明判据来自 specs/ 的查表而不是代码里的默认值
    _expect(
        sr.validate_model(dpr_record, registries=REGISTRIES),
        "display.dpr_not_in_bucket",
    )
    _expect(
        sr.validate_model(gpu_record, registries=REGISTRIES),
        "webgl.renderer_not_in_soc_gpu",
    )
    _expect(
        sr.validate_model(build_record, registries=REGISTRIES),
        "os.build_prefix_mismatch",
    )
    _expect(
        sr.validate_ua(XIAOMI, chrome_ua, registries=REGISTRIES),
        "ua.chrome_below_min_sdk",
    )

    # 缺哪张表必须显式可见，而不是静默通过
    assert sr.Registries().missing() == tuple(sr.REGISTRY_FILE_PATHS)
    assert REGISTRIES.missing() == ()


def test_rejection_only_touches_the_mutated_variant():
    """反例只该在出问题的那个 variant 上留痕，不得连累相邻版本。"""
    record = _patched(XIAOMI, "os", "variants", 2, "version", value="14")
    issues = sr.validate_model(record, registries=REGISTRIES)
    paths = [issue.path for issue in issues]
    assert paths, "反例应至少产出一条 Issue"
    assert all(path.startswith("$.os.variants[2]") for path in paths), paths


# ---------------------------------------------------------------------------
# 二b、同一批反例在真实查表（specs/os、specs/hardware）下仍被拦（t24：F2 收口复验）
# ---------------------------------------------------------------------------


#: 真实查表：S3b 落盘后 missing() 应为空。
REAL = sr.load_registries()


def _production(model_id: str) -> dict:
    """按 id 取 specs/models 里的**生产**记录（真实库，不是 sample 夹具）。"""
    for record in sr.load_models():
        if record["id"] == model_id:
            return record
    raise AssertionError(f"生产库缺少 {model_id}")


def test_real_tables_are_complete():
    """F2 收口：五张查表齐备，缺表即跳过的那四条不变量不再整体跳过。"""
    assert REAL.missing() == ()
    assert REAL.dpr_buckets() == (
        0.75,
        1.0,
        1.33,
        1.5,
        2.0,
        2.5,
        2.625,
        2.75,
        3.0,
        3.5,
        4.0,
    )
    assert REAL.gpus_for("SM8350-AC") == ("Adreno (TM) 660", "Adreno 660")
    assert REAL.prefixes_for("Xiaomi", "15") == ("A",)
    assert REAL.sdk_for("16") == 36
    assert REAL.chrome_range_for("9") == (69, 143)


REAL_EXTRA_CASES: tuple[_Case, ...] = (
    _case(
        "real-01-pixel",
        "UA 与身份一致（Pixel）",
        "ua.pixel_width_mismatch",
        "$",
        lambda: sr.validate_ua(
            XIAOMI,
            QQ_ANDROID_UA.replace("Pixel/1220", "Pixel/1080"),
            registries=REAL,
        ),
    ),
    _case(
        "real-02-dpr-bucket",
        "DPR 合法（真实 11 档密度桶）",
        "display.dpr_not_in_bucket",
        "$.display.css.pixel_ratio",
        lambda: sr.validate_model(
            _patched(
                _patched(
                    XIAOMI,
                    "display",
                    "physical",
                    value={"width_px": 1272, "height_px": 2825, "density_dpi": 500},
                ),
                "display",
                "css",
                value={"width": 407, "height": 904, "pixel_ratio": 3.125},
            ),
            registries=REAL,
        ),
    ),
    _case(
        "real-03-soc-gpu",
        "GPU 与 SoC 一致（真实 soc_gpu 白名单）",
        "webgl.renderer_not_in_soc_gpu",
        "$.webgl.renderer",
        lambda: sr.validate_model(
            _patched(
                _production("android:xiaomi:2106118c"),
                "webgl",
                "renderer",
                value="Mali-G715 Immortalis MC11",
            ),
            registries=REAL,
        ),
    ),
    _case(
        "real-04a-chrome-below",
        "Chrome 下限（真实表 Android 16 → 135）",
        "ua.chrome_below_min_sdk",
        "$",
        lambda: sr.validate_ua(
            XIAOMI,
            WECHAT_ANDROID_UA.replace("Chrome/146.0.7680.178", "Chrome/120.0.6099.144"),
            registries=REAL,
        ),
    ),
    _case(
        "real-04b-chrome-above",
        "Chrome 上限（真实表 Android 9 → 143）",
        "ua.chrome_above_max_sdk",
        "$",
        lambda: sr.validate_ua(
            _android_model("9", 28, ("9", "10")),
            "Mozilla/5.0 (Linux; Android 9; MI 6X Build/PKQ1.180904.001) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.7778.100 "
            "Mobile Safari/537.36",
            registries=REAL,
        ),
    ),
    _case(
        "real-05-build-prefix",
        "Build 与版本匹配（真实前缀族 Xiaomi/15 → A）",
        "os.build_prefix_mismatch",
        "$.os.variants[0].build.id",
        lambda: sr.validate_model(
            _patched(
                XIAOMI, "os", "variants", 0, "build", "id", value="HP1A.250301.001"
            ),
            registries=REAL,
        ),
    ),
    _case(
        "real-06-variant-support",
        "系统版本合法（variant ∈ support）",
        "os.variant_out_of_support",
        "$.os.variants[2].version",
        lambda: sr.validate_model(
            _patched(XIAOMI, "os", "variants", 2, "version", value="14"),
            registries=REAL,
        ),
    ),
    _case(
        "real-07-round",
        "轮内一致（同 device_id 同变体）",
        "round.variant_inconsistent",
        "$[3]",
        lambda: sr.validate_round(
            [
                dict(pick, variant_index=index)
                for pick, index in zip(GOOD_PICKS, (1, 1, 1, 2), strict=True)
            ]
        ),
    ),
    _case(
        "real-08-desktop-ua",
        "桌面不混入",
        "ua.desktop_in_mobile_pool",
        "$",
        lambda: sr.validate_ua(XIAOMI, DESKTOP_UA, registries=REAL),
    ),
    _case(
        "real-09-weight-sum",
        "变体权重合计为 1",
        "os.variant_weight_sum",
        "$.os.variants",
        lambda: sr.validate_model(
            _patched(XIAOMI, "os", "variants", 0, "weight", value=0.44),
            registries=REAL,
        ),
    ),
    _case(
        "real-10-hex-missing",
        "版本四元组（缺 hex 不参与合成）",
        "version.hex_missing",
        "$.android.pool[1].hex",
        lambda: sr.validate_version(
            _patched(
                VERSION_DOC,
                "android",
                "pool",
                1,
                value={"ver": "8.0.73.3060", "xweb": "1430089", "mmwebsdk": "20260101"},
            )
        ),
        "warning",
    ),
)


@pytest.mark.parametrize(
    "case", REAL_EXTRA_CASES, ids=[item.key for item in REAL_EXTRA_CASES]
)
def test_reject_under_real_registries(case: _Case):
    """A4 在真实表下仍全拦：同一条反例换成 specs/os、specs/hardware 的真实查表也要命中。"""
    _expect(case.make(), case.code, level=case.level, path=case.path)


def test_real_density_bucket_accepts_420dpi():
    """反证：S3b 把 420dpi→2.625 补进真实桶后，2.625 是合法值，不得再当反例。"""
    record = _patched(
        XIAOMI,
        "display",
        "physical",
        value={"width_px": 1068, "height_px": 2373, "density_dpi": 420},
    )
    record = _patched(
        record,
        "display",
        "css",
        value={"width": 407, "height": 904, "pixel_ratio": 2.625},
    )
    issues = sr.validate_model(record, registries=REAL)
    _expect_absent(issues, "display.dpr_not_in_bucket")
    assert 2.625 in REAL.dpr_buckets()


# ---------------------------------------------------------------------------
# 四、真实库端到端（A8 的「命中上限规则 = 1 行」，t10 收口）
# ---------------------------------------------------------------------------


#: legacy 根库（受版本控制、可回滚）：2,474 行真实观测 UA。
LEGACY_DEVICE_LIBRARY = ROOT / "DeviceDataDecode.json"
_ANDROID_RE = re.compile(r"Android ([0-9]+(?:\.[0-9]+)*)")
_CHROME_RE = re.compile(r"Chrome/([0-9]+)")


def _legacy_rows() -> list[tuple[str, str, str]]:
    document = json.loads(LEGACY_DEVICE_LIBRARY.read_text(encoding="utf-8"))
    rows: list[tuple[str, str, str]] = []
    for mode, groups in (document.get("modes") or {}).items():
        for group, items in groups.items():
            for item in items:
                rows.append((mode, group, str(item.get("userAgent") or "")))
    return rows


def test_real_library_chrome_upper_bound_is_one_row():
    """真实库端到端：2,474 行里命中 Chrome 上限的只有 1 行（Android 9 + Chrome/144）。

    计划书 §九 A8：命中上限规则的行数 = 1 行，须列出；0 行或多行都要解释。
    这一行是 legacy 库里的真实观测（browser/android，MI 6X，Chrome/144.0.7559.86），
    不是合成结果——合成侧 Chrome 来自版本池（browser 池最高 140），不会撞上限。
    """
    if not LEGACY_DEVICE_LIBRARY.is_file():  # pragma: no cover - 发行包不带 legacy 库
        pytest.skip("根库 DeviceDataDecode.json 不存在，跳过真实库端到端")

    real = sr.load_registries()
    rows = _legacy_rows()
    above: list[tuple[str, str, str, int]] = []
    for mode, group, ua in rows:
        android = _ANDROID_RE.search(ua)
        chrome = _CHROME_RE.search(ua)
        if not (android and chrome):
            continue
        chrome_range = real.chrome_range_for(android.group(1))
        if chrome_range is None:
            continue
        _minimum, maximum = chrome_range
        major = int(chrome.group(1))
        if maximum is not None and major > maximum:
            above.append((mode, group, android.group(1), major))

    assert len(rows) == 2474, f"legacy 库行数应为 2,474，实际 {len(rows)}"
    assert len(above) == 1, f"命中 Chrome 上限的行应为 1 行，实际 {len(above)}：{above}"
    mode, group, version, major = above[0]
    assert (mode, group, version) == ("browser", "android", "9"), above[0]
    assert major == 144, above[0]
