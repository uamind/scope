"""libs/ua_builder.py 的快照与拒绝用例（计划书 S5 / §3.4 / §4.2）。

覆盖三件事：

1. **确定性**：同一 (机型, 变体, 壳, 版本池条目, 网络, rng 初始状态) 两次合成
   逐字节相同；8 类壳 + Android WebView 各有至少一条快照。
2. **联动约束**：QQ Android Pixel/ 与 StatusBarHeight/GlobalDensityScale 由规格推导；
   微信 Android 的 Chrome/XWEB/MMWEBSDK 来自同一条变体记录；hex 来自版本池且
   0x28/0x18 分族；REV 唯一且可注入。
3. **拒绝合成**：缺 hex、缺 Pixel 宽度、缺 status_bar_dp、密度比超差、缺 Build、
   平台不匹配、variant_index 越界，全部抛 UABuildError（带 code），不拼串。
"""

from __future__ import annotations

import copy
import random
import re
from pathlib import Path

import pytest

from libs import spec_registry, ua_builder

ROOT = Path(__file__).resolve().parents[1]
SPECS_ROOT = ROOT / "specs"
SHELLS = spec_registry.load_shells(SPECS_ROOT)
MODELS = {
    record["id"]: record
    for record in (
        spec_registry.read_jsonl(SPECS_ROOT / "models" / "sample.android.jsonl")
        + spec_registry.read_jsonl(SPECS_ROOT / "models" / "sample.ios.jsonl")
    )
}

#: 本文件只验证 UA↔身份/系统版本一致性，不注入 min_sdk_matrix：QQ/灵魂内嵌 TBS 的
#: Chrome/121 是库内真实组合（Android 16 上依然如此），「Chrome 下限」属于编译器按壳
#: 类型挑选候选时的矩阵判定，不是 UA 与机型同一性的判据。缺表即跳过对应检查。
REGISTRIES = spec_registry.Registries()

XIAOMI = "android:xiaomi:24117rk2cc"
IPHONE = "ios:apple:iphone-15-pro"

CASES = [
    {
        "shell_file": "wechat",
        "shell_id": "wechat.android",
        "model_id": XIAOMI,
        "variant_index": 1,
        "version_entry": {
            "ver": "8.0.74.3120",
            "hex": "0x28004A36",
            "xweb": "1460093",
            "mmwebsdk": "20260502",
        },
        "net_type": "wifi",
        "session": None,
        "expected": (
            "Mozilla/5.0 (Linux; Android 16; 24117RK2CC Build/BP2A.250605.015; wv) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/146.0.7680.178 "
            "Mobile Safari/537.36 XWEB/1460093 MMWEBSDK/20260502 MMWEBID/534439589175 "
            "REV/50a4a3a6d07f5c0c332f8b1224083fd22b902f89 MicroMessenger/8.0.74.3120"
            "(0x28004A36) WeChat/arm64 Weixin NetType/WIFI Language/zh_CN ABI/arm64"
        ),
    },
    {
        "shell_file": "wechat",
        "shell_id": "wechat.ios",
        "model_id": IPHONE,
        "variant_index": 2,
        "version_entry": {"ver": "8.0.74", "hex": "0x18004a2b"},
        "net_type": "wifi",
        "session": None,
        "expected": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.74(0x18004a2b) "
            "NetType/WIFI Language/zh_CN"
        ),
    },
    {
        "shell_file": "qq",
        "shell_id": "qq.android",
        "model_id": XIAOMI,
        "variant_index": 1,
        "version_entry": {
            "ver": "9.2.27.31300",
            "build": "12160",
            "appid": "537323309",
        },
        "net_type": "wifi",
        "session": {"variant_id": "tbs047501"},
        "expected": (
            "Mozilla/5.0 (Linux; Android 16; 24117RK2CC Build/BP2A.250605.015; wv) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/121.0.6167.71 "
            "MQQBrowser/6.2 TBS/047501 Mobile Safari/537.36 V1_AND_SQ_9.2.27_12160_YYB_D "
            "QQ/9.2.27.31300 NetType/WIFI WebP/0.3.0 AppId/537323309 Pixel/1220 "
            "StatusBarHeight/72 SimpleUISwitch/0 QQTheme/1000 StudyMode/0 CurrentMode/0 "
            "CurrentFontScale/1.0 GlobalDensityScale/0.9 AllowLandscape/false InMagicWin/0"
        ),
    },
    {
        "shell_file": "qq",
        "shell_id": "qq.ios",
        "model_id": IPHONE,
        "variant_index": 2,
        "version_entry": {"ver": "9.2.85.609", "appid": "537350334"},
        "net_type": "4g",
        "session": None,
        "expected": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Mobile/15E148 QQ/9.2.85.609 V1_IPH_SQ_9.2.85_1_APP_A "
            "Pixel/1179 MiniAppEnable SimpleUISwitch/0 StudyMode/0 CurrentMode/0 "
            "CurrentFontScale/1.000000 QQTheme/1000 AppId/537350334 Core/WKWebView "
            "Device/Apple(iPhone 15 Pro) NetType/4G QQExt/0 QBWebViewType/1 WKType/1"
        ),
    },
    {
        "shell_file": "soul",
        "shell_id": "soul.android",
        "model_id": XIAOMI,
        "variant_index": 1,
        "version_entry": {"ver": "6.38.0"},
        "net_type": "wifi",
        "session": {"variant_id": "chrome121-tbs048919"},
        "expected": (
            "Mozilla/5.0 (Linux; Android 16; 24117RK2CC Build/BP2A.250605.015; wv) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/121.0.6167.71 "
            "MQQBrowser/6.2 TBS/048919 Mobile Safari/537.36 SoulApp/6.38.0/"
            "MjQxMTdSSzJDQzi05lKn8g__370d9e260e27136550a4a3a6d07f5c0c/02271706/"
            "arm64-v8a/a"
        ),
    },
    {
        "shell_file": "soul",
        "shell_id": "soul.ios",
        "model_id": IPHONE,
        "variant_index": 2,
        "version_entry": {"ver": "6.38.0"},
        "net_type": "wifi",
        "session": None,
        "expected": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Mobile/15E148 SoulBegin-iOS-6.38.0-WIFI-SoulEnd"
        ),
    },
    {
        "shell_file": "browser",
        "shell_id": "browser.android",
        "model_id": XIAOMI,
        "variant_index": 1,
        "version_entry": {},
        "net_type": "wifi",
        "session": {"variant_id": "huawei-16_0_5_311"},
        "expected": (
            "Mozilla/5.0 (Linux; Android 16; 24117RK2CC Build/BP2A.250605.015) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.7204.180 "
            "HuaweiBrowser/16.0.5.311 Mobile Safari/537.36"
        ),
    },
    {
        "shell_file": "browser",
        "shell_id": "safari.ios",
        "model_id": IPHONE,
        "variant_index": 2,
        "version_entry": {},
        "net_type": "wifi",
        "session": None,
        "expected": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Version/18.7 Mobile/15E148 Safari/604.1"
        ),
    },
    {
        "shell_file": "webview",
        "shell_id": "webview.android",
        "model_id": XIAOMI,
        "variant_index": 1,
        "version_entry": {},
        "net_type": "wifi",
        "session": {"variant_id": "chrome146"},
        "expected": (
            "Mozilla/5.0 (Linux; Android 16; 24117RK2CC Build/BP2A.250605.015; wv) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/146.0.7680.178 "
            "Mobile Safari/537.36"
        ),
    },
]

CASE_IDS = [case["shell_id"] for case in CASES]
REQUIRED_SHELLS = {
    "wechat.android",
    "wechat.ios",
    "qq.android",
    "qq.ios",
    "soul.android",
    "soul.ios",
    "browser.android",
    "safari.ios",
    "webview.android",
}


def _case(shell_id: str) -> dict:
    for case in CASES:
        if case["shell_id"] == shell_id:
            return case
    raise AssertionError(f"缺少用例 {shell_id}")


def _build_case(
    case: dict,
    *,
    model: dict | None = None,
    version_entry: dict | None = None,
    net_type: str | None = None,
    session: dict | None = None,
    rng: random.Random | None = None,
) -> str:
    shell = ua_builder.find_shell(SHELLS[case["shell_file"]], case["shell_id"])
    return ua_builder.build_ua(
        model if model is not None else MODELS[case["model_id"]],
        case["variant_index"],
        shell,
        version_entry if version_entry is not None else case["version_entry"],
        net_type if net_type is not None else case["net_type"],
        rng if rng is not None else random.Random(7),
        session=session if session is not None else case["session"],
    )


def _expect_error(code: str, case: dict, **overrides) -> ua_builder.UABuildError:
    with pytest.raises(ua_builder.UABuildError) as excinfo:
        _build_case(case, **overrides)
    assert excinfo.value.code == code
    return excinfo.value


def test_all_required_shells_have_snapshots():
    """8 类壳 + Android WebView 全部有快照用例（验收口径）。"""
    assert set(CASE_IDS) == REQUIRED_SHELLS
    assert set(SHELLS) == {"wechat", "qq", "soul", "browser", "webview"}


@pytest.mark.parametrize("case", CASES, ids=CASE_IDS)
def test_shell_snapshot(case):
    """每条壳的实际 UA 与冻结快照逐字节一致。"""
    assert _build_case(case) == case["expected"]


@pytest.mark.parametrize("case", CASES, ids=CASE_IDS)
def test_build_is_deterministic(case):
    """同一初始种子两次合成完全相同（计划书 §八 可复现）。"""
    first = _build_case(case)
    second = _build_case(case)
    assert first == second == case["expected"]


@pytest.mark.parametrize("case", CASES, ids=CASE_IDS)
def test_built_ua_passes_model_invariants(case):
    """合成结果能通过 spec_registry 的 UA↔机型不变量（Pixel/Device/系统版本）。"""
    user_agent = _build_case(case)
    issues = spec_registry.validate_ua(
        MODELS[case["model_id"]], user_agent, registries=REGISTRIES
    )
    assert issues == []


def test_wechat_android_triplet_comes_from_single_variant_record():
    """Chrome/XWEB/MMWEBSDK 三者必须来自同一条 variants 记录。"""
    case = _case("wechat.android")
    user_agent = _build_case(case)
    match = re.search(
        r"Chrome/([0-9.]+) Mobile Safari/537\.36 XWEB/([0-9]+) MMWEBSDK/([0-9]+)",
        user_agent,
    )
    assert match is not None
    chrome, xweb, mmwebsdk = match.groups()
    assert xweb == case["version_entry"]["xweb"]
    assert mmwebsdk == case["version_entry"]["mmwebsdk"]
    variants = ua_builder.find_shell(SHELLS["wechat"], "wechat.android")["variants"]
    record = next(item for item in variants if item["constants"]["xweb"] == xweb)
    assert record["constants"] == {
        "chrome_version": chrome,
        "xweb": xweb,
        "mmwebsdk": mmwebsdk,
    }


def test_qq_android_derives_pixel_and_status_bar_but_density_uses_constant():
    """Pixel/StatusBarHeight 由规格推导；无观测时 GlobalDensityScale 用壳常量 0.9。"""
    user_agent = _build_case(_case("qq.android"))
    assert "Pixel/1220" in user_agent  # display.physical.width_px
    assert "StatusBarHeight/72" in user_agent  # 24dp × 480dpi/160
    assert "GlobalDensityScale/0.9" in user_agent  # 壳常量（库内众数 155/297）
    assert "GlobalDensityScale/1.0" not in user_agent


def test_qq_android_density_scale_observed_is_used_without_cross_check():
    """F5：有 UA 观测 density_scale 就直接用，不再与 (dpi/160)/pixel_ratio 比较。"""
    model = copy.deepcopy(MODELS[XIAOMI])
    model["display"]["vendor_overrides"]["density_scale"] = 1.02
    user_agent = _build_case(_case("qq.android"), model=model)
    assert "GlobalDensityScale/1.02" in user_agent

    model["display"]["vendor_overrides"]["density_scale"] = 0.94
    user_agent = _build_case(_case("qq.android"), model=model)
    assert "GlobalDensityScale/0.94" in user_agent


def test_wechat_android_rejects_missing_hex():
    """版本池缺 hex：拒绝合成，不拼一个看起来对的码（计划书 §五 规则 3）。"""
    version_entry = {
        "ver": "8.0.74.3120",
        "hex": None,
        "xweb": "1460093",
        "mmwebsdk": "20260502",
    }
    error = _expect_error(
        "ua.missing_hex", _case("wechat.android"), version_entry=version_entry
    )
    assert "hex" in error.message


def test_wechat_ios_rejects_android_hex_family():
    """iOS 微信 hex 必须 0x18 前缀，Android 的 0x28 值不许跨族。"""
    version_entry = {"ver": "8.0.74", "hex": "0x28004A36"}
    _expect_error(
        "ua.hex_family_mismatch", _case("wechat.ios"), version_entry=version_entry
    )


def test_wechat_android_rejects_unregistered_xweb_linkage():
    """版本池给了壳 variants 里没有的 XWEB：拒绝组合，而不是换一个 XWEB 拼。"""
    version_entry = {
        "ver": "8.0.74.3120",
        "hex": "0x28004A36",
        "xweb": "9999999",
        "mmwebsdk": "20260502",
    }
    _expect_error(
        "ua.linkage_mismatch", _case("wechat.android"), version_entry=version_entry
    )


def test_qq_android_rejects_missing_pixel_width():
    """缺 display.physical.width_px：QQ 的 Pixel/ 无法生成，拒绝。"""
    model = copy.deepcopy(MODELS[XIAOMI])
    model["display"]["physical"]["width_px"] = None
    _expect_error("ua.missing_pixel_width", _case("qq.android"), model=model)


def test_qq_android_rejects_unregistered_status_bar_dp():
    """系统版本不在 status_bar_dp 表里：拒绝合成，不按 24dp 猜。"""
    model = copy.deepcopy(MODELS[XIAOMI])
    model["os"]["variants"][1]["version"] = "18"
    _expect_error("ua.status_bar_dp_unregistered", _case("qq.android"), model=model)


def test_qq_android_rejects_missing_appid_and_build():
    """AppId 与 Build 序号都必须来自版本池。"""
    _expect_error(
        "ua.missing_appid",
        _case("qq.android"),
        version_entry={"ver": "9.2.27.31300", "build": "12160"},
    )
    _expect_error(
        "ua.missing_qq_build",
        _case("qq.android"),
        version_entry={"ver": "9.2.27.31300", "appid": "537323309"},
    )


def test_browser_android_rejects_missing_build_id():
    """模板用到 Build 但机型未采集：拒绝合成。"""
    model = copy.deepcopy(MODELS[XIAOMI])
    model["os"]["variants"][1]["build"]["id"] = None
    _expect_error("ua.missing_build", _case("browser.android"), model=model)


def test_rejects_platform_mismatch():
    """iOS 壳不许套 Android 机型。"""
    _expect_error("ua.platform_mismatch", _case("wechat.ios"), model=MODELS[XIAOMI])


def test_rejects_out_of_range_variant_index():
    """variant_index 越界直接拒绝。"""
    with pytest.raises(ua_builder.UABuildError) as excinfo:
        ua_builder.build_ua(
            MODELS[IPHONE],
            99,
            ua_builder.find_shell(SHELLS["browser"], "safari.ios"),
            {},
            "wifi",
            random.Random(7),
        )
    assert excinfo.value.code == "ua.invalid_variant_index"


def test_rev_is_unique_per_build_and_can_be_injected():
    """同一个 rng 连续两条 UA 的 REV 不同；session 可注入固定 REV/MMWEBID。"""
    case = _case("wechat.android")
    rng = random.Random(7)
    first = _build_case(case, rng=rng)
    second = _build_case(case, rng=rng)
    revs = [
        re.search(r"REV/([0-9a-f]+)", first).group(1),
        re.search(r"REV/([0-9a-f]+)", second).group(1),
    ]
    assert all(re.fullmatch(r"[0-9a-f]{40}", rev) for rev in revs)
    assert revs[0] != revs[1]

    injected = "0123456789abcdef0123456789abcdef01234567"
    session = {"rev": injected, "mmwebid": "123456"}
    user_agent = _build_case(case, session=session)
    assert f"REV/{injected}" in user_agent
    assert "MMWEBID/123456" in user_agent


def test_invalid_rev_is_rejected():
    """注入的 REV 形状不对：拒绝，而不是写进 UA。"""
    _expect_error(
        "ua.invalid_rev",
        _case("wechat.android"),
        session={"rev": "not-a-rev"},
    )


def test_find_shell_and_iter_shells():
    """壳集合按 id 取单壳；未知 id 抛 ua.unknown_shell。"""
    shells = list(ua_builder.iter_shells(SHELLS["qq"]))
    assert [shell["id"] for shell in shells] == ["qq.android", "qq.ios"]
    assert ua_builder.find_shell(SHELLS["qq"], "qq.ios")["platform"] == "ios"
    with pytest.raises(ua_builder.UABuildError) as excinfo:
        ua_builder.find_shell(SHELLS["qq"], "qq.windows")
    assert excinfo.value.code == "ua.unknown_shell"


def test_net_type_normalization():
    """网络类型归一；未知取值拒绝。"""
    assert ua_builder.normalize_net_type("wifi") == "WIFI"
    assert ua_builder.normalize_net_type("WLAN") == "WIFI"
    assert ua_builder.normalize_net_type("4g") == "4G"
    with pytest.raises(ua_builder.UABuildError) as excinfo:
        ua_builder.normalize_net_type("satellite")
    assert excinfo.value.code == "ua.invalid_net_type"


@pytest.mark.parametrize("name", sorted(SHELLS))
def test_shell_files_pass_schema_and_validator(name):
    """specs/shells/*.json 同时通过 shell.schema.json 与 validate_shell()。"""
    schema = spec_registry.load_schema("shell")
    document = SHELLS[name]
    assert spec_registry.validate_against_schema(document, schema) == []
    assert spec_registry.validate_shell(document) == []


def test_round_four_shells_share_one_os_variant():
    """同一轮四壳共用 os.variants[1]：系统版本与 Build 完全一致（计划书 §4.2 / A7）。"""
    shell_ids = ("wechat.android", "qq.android", "soul.android", "browser.android")
    user_agents = [_build_case(_case(shell_id)) for shell_id in shell_ids]
    assert all("Android 16" in ua for ua in user_agents)
    builds = [re.search(r"Build/([^;)]+)", ua).group(1) for ua in user_agents]
    assert builds == ["BP2A.250605.015"] * 4
    assert "Pixel/1220" in user_agents[1]


# ---------------------------------------------------------------------------
# S5b：QQ 安卓观测优先（vendor_overrides.status_bar_px / density_scale / font_scale）
# ---------------------------------------------------------------------------


def _observed_qq_model() -> dict:
    """模拟 t12 落地的观测记录：dpi/DPR 未采集，但 UA 自带三项观测值。"""
    model = copy.deepcopy(MODELS[XIAOMI])
    model["display"]["physical"]["density_dpi"] = None
    model["display"]["css"]["pixel_ratio"] = None
    model["display"]["vendor_overrides"] = {
        "status_bar_px": 107,
        "density_scale": 0.90000004,
        "font_scale": 1.0625,
    }
    return model


def test_qq_android_observed_overrides_snapshot():
    """观测优先快照：status_bar_px/density_scale/font_scale 直接来自 vendor_overrides。

    变更原因（S5b）：QQ 安卓不再依赖 density_dpi；有观测值时原值输出，
    StatusBarHeight 由 72（24dp×480/160）变为观测值 107，
    GlobalDensityScale/CurrentFontScale 同理。旧快照（无观测值）保持不变。
    """
    case = _case("qq.android")
    user_agent = _build_case(case, model=_observed_qq_model())
    assert user_agent == (
        "Mozilla/5.0 (Linux; Android 16; 24117RK2CC Build/BP2A.250605.015; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/121.0.6167.71 "
        "MQQBrowser/6.2 TBS/047501 Mobile Safari/537.36 V1_AND_SQ_9.2.27_12160_YYB_D "
        "QQ/9.2.27.31300 NetType/WIFI WebP/0.3.0 AppId/537323309 Pixel/1220 "
        "StatusBarHeight/107 SimpleUISwitch/0 QQTheme/1000 StudyMode/0 CurrentMode/0 "
        "CurrentFontScale/1.0625 GlobalDensityScale/0.90000004 AllowLandscape/false "
        "InMagicWin/0"
    )


def test_qq_android_observed_status_bar_skips_dpi_derivation():
    """给了 status_bar_px 就不再需要 density_dpi（两者缺一即可合成）。"""
    model = _observed_qq_model()
    assert model["display"]["physical"]["density_dpi"] is None
    user_agent = _build_case(_case("qq.android"), model=model)
    assert "StatusBarHeight/107" in user_agent
    assert "GlobalDensityScale/0.90000004" in user_agent


def test_qq_android_rejects_when_status_bar_and_dpi_missing():
    """status_bar_px 与 density_dpi 都缺：拒绝合成，码 ua.missing_status_bar。"""
    model = _observed_qq_model()
    model["display"]["vendor_overrides"]["status_bar_px"] = None
    _expect_error("ua.missing_status_bar", _case("qq.android"), model=model)


def test_qq_android_density_scale_out_of_range_only_warns():
    """超合理区间（0.75–1.25）只 warning，不拒绝合成；观测值原样进入 UA。"""
    model = copy.deepcopy(MODELS[XIAOMI])
    model["display"]["vendor_overrides"]["status_bar_px"] = 107
    model["display"]["vendor_overrides"]["density_scale"] = 1.4
    user_agent = _build_case(_case("qq.android"), model=model)
    assert "GlobalDensityScale/1.4" in user_agent

    issues = spec_registry.validate_model(model)
    warnings = [
        issue for issue in issues if issue.code == "display.density_scale_out_of_range"
    ]
    assert warnings and warnings[0].level == "warning"
    assert [issue for issue in issues if issue.level == "error"] == []


def test_qq_android_observed_density_scale_consistent_with_dpi():
    """有 dpi 也不做交叉校验：观测值 0.90000004 直接采用。"""
    model = copy.deepcopy(MODELS[XIAOMI])
    model["display"]["physical"]["density_dpi"] = 432
    model["display"]["vendor_overrides"]["status_bar_px"] = 107
    model["display"]["vendor_overrides"]["density_scale"] = 0.90000004
    user_agent = _build_case(_case("qq.android"), model=model)
    assert "GlobalDensityScale/0.90000004" in user_agent
    assert "StatusBarHeight/107" in user_agent


# ---------------------------------------------------------------------------
# S5c：Safari iOS 的 Version/ 从系统版本派生（不需要独立版本池）
# ---------------------------------------------------------------------------


def test_safari_ios_derives_version_from_os_variant_without_pool():
    """safari.ios 传 version_entry=None：Version/ 与 iPhone OS 都来自 os.variants[i]。"""
    shells = spec_registry.load_shells(SPECS_ROOT)
    safari = ua_builder.find_shell(shells["browser"], "safari.ios")
    model = MODELS[IPHONE]

    user_agent = ua_builder.build_ua(model, 2, safari, None, "wifi", random.Random(7))
    assert "CPU iPhone OS 18_7 like Mac OS X" in user_agent
    assert "Version/18.7 Mobile/15E148 Safari/604.1" in user_agent

    older = ua_builder.build_ua(model, 0, safari, None, "wifi", random.Random(7))
    assert "CPU iPhone OS 17_0 like Mac OS X" in older
    assert "Version/17.0 Mobile/15E148 Safari/604.1" in older


def test_safari_ios_version_follows_os_variant_change():
    """改 os.variants[i].version 后 Version/ 跟着变（含 patch：18.0.1）。"""
    shells = spec_registry.load_shells(SPECS_ROOT)
    safari = ua_builder.find_shell(shells["browser"], "safari.ios")
    model = copy.deepcopy(MODELS[IPHONE])
    model["os"]["variants"][2]["version"] = "18.0.1"

    user_agent = ua_builder.build_ua(model, 2, safari, None, "wifi", random.Random(7))
    assert "CPU iPhone OS 18_0_1 like Mac OS X" in user_agent
    assert "Version/18.0.1 Mobile/15E148 Safari/604.1" in user_agent


def test_browser_android_chrome_version_comes_from_pool():
    """browser.android：池的 full chrome_version 覆盖壳 variants 的固定值，品牌段仍来自 variant。"""
    model = MODELS[XIAOMI]
    entry = {"ver": "97", "chrome_version": "97.0.4692.98"}
    user_agent = _build_case(
        _case("browser.android"),
        model=model,
        version_entry=entry,
        session={"variant_id": "huawei-16_0_5_311"},
    )
    assert "Chrome/97.0.4692.98" in user_agent
    assert "Chrome/138.0.7204.180" not in user_agent
    assert "HuaweiBrowser/16.0.5.311" in user_agent


def test_webview_android_chrome_version_comes_from_pool():
    """webview.android：Chrome 版本同样以池为准（壳 variant 只兜底）。"""
    shells = spec_registry.load_shells(SPECS_ROOT)
    webview = ua_builder.find_shell(shells["webview"], "webview.android")
    model = MODELS[XIAOMI]
    entry = {"ver": "97", "chrome_version": "97.0.4692.98"}
    user_agent = ua_builder.build_ua(model, 1, webview, entry, "wifi", random.Random(7))
    assert "Chrome/97.0.4692.98" in user_agent
    assert "Chrome/146.0.7680.178" not in user_agent


def test_browser_android_pool_major_replaces_variant_major():
    """池只给主版本时：主版本段取池，完整串的 patch 段保留壳兜底。"""
    user_agent = _build_case(
        _case("browser.android"),
        version_entry={"ver": "140"},
        session={"variant_id": "huawei-16_0_5_311"},
    )
    assert "Chrome/140.0.7204.180" in user_agent
