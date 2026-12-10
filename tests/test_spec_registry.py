"""libs/spec_registry.py 与 specs/schema/* 的正向用例（计划书 S1 交付）。

S1 的验收口径是「合法记录通过、Issue 排序稳定」；A4 的 8 个反例集属于 S9 验收
任务，这里不重复。本文件证明四件事：

1. schema 三件套都是 draft 2020-12、只引用本地 $defs（不引第三方校验库）；
2. specs/models/sample.*.jsonl 每行同时通过 schema 与 §七 不变量（注入 §七 依赖
   的查表数据后，error 与 warning 均为 0）；
3. 加载器（load_models / load_shells / load_versions / load_schema / Registries）
   只认规范路径，sample.*.jsonl 默认不进生产池；
4. Issue 的排序键与返回顺序稳定（同一输入两次调用逐项相同）。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from libs import spec_registry

ROOT = Path(__file__).resolve().parents[1]
SPECS_ROOT = ROOT / "specs"
SAMPLE_MODELS = (
    SPECS_ROOT / "models" / "sample.android.jsonl",
    SPECS_ROOT / "models" / "sample.ios.jsonl",
)
SCHEMA_NAMES = ("model", "shell", "version")

#: §七 不变量依赖的查表数据（真实实现由 S3 落到 specs/os 与 specs/hardware）。
REGISTRIES = spec_registry.Registries(
    sdk_map={"12": 31, "13": 33, "14": 34, "15": 35, "16": 36},
    build_prefix_family={"Xiaomi": {"15": ["A"], "16": ["B"]}},
    min_sdk_matrix={"16": 130},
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

WECHAT_ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 16; 24117RK2CC Build/BP2A.250605.015; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/146.0.7680.178 "
    "Mobile Safari/537.36 XWEB/1460093 MMWEBSDK/20260502 MMWEBID/1234 "
    "REV/6d2de5cb MicroMessenger/8.0.74.3120(0x28004A36) WeChat/arm64 Weixin "
    "NetType/WIFI Language/zh_CN ABI/arm64"
)
QQ_ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 16; 24117RK2CC Build/BP2A.250605.015; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/146.0.7680.178 "
    "Mobile Safari/537.36 MQQBrowser/6.2 TBS/047501 V1_AND_SQ_9.2.27_3000_YYB_D "
    "QQ/9.2.27.31300 NetType/WIFI WebP/0.3.0 AppId/537323309 Pixel/1220 "
    "StatusBarHeight/72 CurrentFontScale/1.0 GlobalDensityScale/1.0"
)
QQ_IOS_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Mobile/15E148 QQ/9.2.27 V1_IPH_SQ_9.2.27_1_APP_A "
    "Pixel/1179 MiniAppEnable Device/Apple(iPhone 15 Pro) NetType/WIFI QQExt/0 "
    "QBWebViewType/1 WKType/1"
)

#: 版本池正向夹具（四元组完整，占比合计为 1）。
VERSION_DOC = {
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
    "iphone": {
        "pool": [
            {"ver": "8.0.74", "hex": "0x18004a2d"},
            {"ver": "8.0.73", "hex": "0x18004836"},
        ],
        "ratio": {"8.0.74": 0.7, "8.0.73": 0.3},
    },
}

#: 壳文法正向夹具（模板槽位与 tokens 一一对应）。
SHELL_DOC = {
    "id": "wechat.android",
    "app": "wechat",
    "platform": "android",
    "template": (
        "Mozilla/5.0 (Linux; Android {os_version}; {model} Build/{build_id}; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/{chrome_version} "
        "Mobile Safari/537.36 XWEB/{xweb} MMWEBSDK/{mmwebsdk} "
        "MicroMessenger/{wechat_version}({wechat_hex}) NetType/{net_type} ABI/{abi}"
    ),
    "tokens": {
        "os_version": {"source": "model.os.variants.version", "required": True},
        "model": {"source": "model.identity.model", "required": True},
        "build_id": {"source": "model.os.variants.build.id", "required": False},
        "chrome_version": {"source": "version.chrome_version", "required": True},
        "xweb": {"source": "version.xweb", "required": True},
        "mmwebsdk": {"source": "version.mmwebsdk", "required": True},
        "wechat_version": {"source": "version.ver", "required": True},
        "wechat_hex": {"source": "version.hex", "required": True},
        "net_type": {"source": "session.net_type", "required": True},
        "abi": {"source": "model.os.variants.abi", "required": False},
    },
    "constants": {
        "webkit": "AppleWebKit/537.36",
        "mobile_safari": "Mobile Safari/537.36",
    },
    "invariants": [
        {
            "id": "xweb-group",
            "kind": "table",
            "lhs": "chrome_version",
            "table": "specs/versions/wechat.json",
        },
        {
            "id": "pixel-width",
            "kind": "equals",
            "lhs": "display.physical.width_px",
            "rhs": "ua.pixel",
        },
    ],
    "variants": [
        {
            "id": "tablet",
            "when": {"form_factor": "tablet"},
            "template": None,
            "constants": {},
        }
    ],
    "sources": [],
    "notes": "夹具：只用于证明 schema 与 validate_shell 的正向路径。",
}


def _sample_records() -> list[dict]:
    records: list[dict] = []
    for path in SAMPLE_MODELS:
        records.extend(spec_registry.read_jsonl(path))
    return records


def _sample_by_id(model_id: str) -> dict:
    for record in _sample_records():
        if record["id"] == model_id:
            return record
    raise AssertionError(f"样例库缺少 {model_id}")


@pytest.mark.parametrize("name", SCHEMA_NAMES)
def test_schema_is_draft_2020_12_with_local_refs(name):
    """schema 三件套均为 draft 2020-12，且 $ref 只指向本地 $defs。"""
    document = spec_registry.load_schema(name)
    assert document["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert document["$id"].endswith(f"{name}.schema.json")
    assert isinstance(document.get("$defs"), dict)

    refs = []

    def collect(node):
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str):
                refs.append(ref)
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)

    collect(document)
    assert refs, f"{name} schema 应至少有一个 $ref"
    assert all(ref.startswith("#/$defs/") for ref in refs)


def test_schema_files_exist_for_all_three_specs():
    """specs/schema/ 下三件套齐全，且目录里每个 schema 都是 draft 2020-12。"""
    paths = sorted((SPECS_ROOT / "schema").glob("*.schema.json"))
    names = {path.name for path in paths}
    assert {"model.schema.json", "shell.schema.json", "version.schema.json"} <= names
    for path in paths:
        document = json.loads(path.read_text(encoding="utf-8"))
        assert document["$schema"] == "https://json-schema.org/draft/2020-12/schema"


@pytest.mark.parametrize("path", SAMPLE_MODELS, ids=lambda item: Path(item).name)
def test_sample_records_pass_model_schema(path):
    """样例 JSONL 每行都能被 model.schema.json 校验通过。"""
    schema = spec_registry.load_schema("model")
    records = spec_registry.read_jsonl(path)
    assert records, f"{path} 不应为空"
    for record in records:
        assert spec_registry.validate_against_schema(record, schema) == [], record.get(
            "id"
        )


@pytest.mark.parametrize("path", SAMPLE_MODELS, ids=lambda item: Path(item).name)
def test_sample_records_pass_invariants(path):
    """样例记录在注入 §七 查表后必须零 Issue（正向夹具）。"""
    for record in spec_registry.read_jsonl(path):
        assert spec_registry.validate_model(record, registries=REGISTRIES) == [], (
            record.get("id")
        )


def test_validate_model_without_registries_skips_table_checks():
    """缺查表文件时不臆造判据：跳过需要表的检查，样例仍然零 Issue。"""
    for record in _sample_records():
        assert spec_registry.validate_model(record) == [], record.get("id")
    assert spec_registry.Registries().missing() == tuple(
        spec_registry.REGISTRY_FILE_PATHS
    )


def test_validate_ua_accepts_plan_samples():
    """计划书 §4.2 的三条 UA 与机型规格一致（Pixel/Device/Apple/Chrome 下限）。"""
    xiaomi = _sample_by_id("android:xiaomi:24117rk2cc")
    iphone = _sample_by_id("ios:apple:iphone-15-pro")
    assert (
        spec_registry.validate_ua(xiaomi, WECHAT_ANDROID_UA, registries=REGISTRIES)
        == []
    )
    assert spec_registry.validate_ua(xiaomi, QQ_ANDROID_UA, registries=REGISTRIES) == []
    assert spec_registry.validate_ua(iphone, QQ_IOS_UA, registries=REGISTRIES) == []


def test_validate_model_accepts_ua_samples():
    """把 UA 样例挂到机型上校验，同样零 Issue。"""
    xiaomi = _sample_by_id("android:xiaomi:24117rk2cc")
    issues = spec_registry.validate_model(
        xiaomi,
        registries=REGISTRIES,
        ua_samples=(WECHAT_ANDROID_UA, QQ_ANDROID_UA),
    )
    assert issues == []


def test_validate_round_accepts_four_shells_sharing_variant():
    """同一 device_id 的四个壳共用同一个 os.variants[i] 时零 Issue。"""
    picks = [
        {
            "device_id": "dev-0001",
            "model_id": "android:xiaomi:24117rk2cc",
            "variant_index": 1,
        }
        for _ in range(4)
    ]
    assert spec_registry.validate_round(picks) == []


def test_version_spec_passes_schema_and_validator():
    """版本池正向夹具：schema 与联动/占比校验均为零 Issue。"""
    document = copy.deepcopy(VERSION_DOC)
    schema = spec_registry.load_schema("version")
    assert spec_registry.validate_against_schema(document, schema) == []
    assert spec_registry.validate_version(document) == []


def test_shell_spec_passes_schema_and_validator():
    """壳文法正向夹具：schema 与模板/token 一致性校验均为零 Issue。"""
    document = copy.deepcopy(SHELL_DOC)
    schema = spec_registry.load_schema("shell")
    assert spec_registry.validate_against_schema(document, schema) == []
    assert spec_registry.validate_shell(document) == []


def test_issue_sort_key_and_level_order():
    """Issue 排序键：error < warning < info，同级按 path / code / message。"""
    issues = [
        spec_registry.Issue("info", "z", "$.a", "信息"),
        spec_registry.Issue("warning", "b", "$.b", "告警"),
        spec_registry.Issue("error", "c", "$.b", "错误"),
        spec_registry.Issue("error", "a", "$.a", "错误"),
    ]
    ordered = sorted(issues, key=spec_registry.issue_sort_key)
    assert [(item.level, item.path, item.code) for item in ordered] == [
        ("error", "$.a", "a"),
        ("error", "$.b", "c"),
        ("warning", "$.b", "b"),
        ("info", "$.a", "z"),
    ]
    # Issue 是值对象：可哈希、可比较相等，方便测试断言
    assert spec_registry.Issue("error", "a", "$.a", "错误") in set(ordered)
    with pytest.raises(ValueError):
        spec_registry.Issue("fatal", "a", "$.a", "未知严重度")


def test_validate_model_issue_order_is_stable():
    """同一份输入两次校验得到逐项相同、且按 sort_key 有序的 Issue 列表。

    这里刻意只构造排序所需的多条 Issue（不是 A4 的反例集）。
    """
    record = copy.deepcopy(_sample_by_id("android:xiaomi:24117rk2cc"))
    record["os"]["variants"][0]["weight"] = 0.9  # 权重合计 1.56
    record["display"]["css"]["width"] = 500  # 500×3 与 physical 1220 不符
    record["display"]["form_factor"] = "tablet"  # tags 无 tablet，且对角线 6.19 < 7
    record["os"]["variants"][0]["build"]["id"] = (
        "ZP3A.240617.008"  # 不属于 Xiaomi/A 前缀族
    )

    issues = spec_registry.validate_model(record, registries=REGISTRIES)
    codes = [issue.code for issue in issues]
    assert set(codes) == {
        "display.css_width_mismatch",
        "display.tablet_diagonal_too_small",
        "display.tablet_tag_mismatch",
        "os.build_prefix_mismatch",
        "os.variant_weight_sum",
    }
    assert len(codes) == 5
    assert issues == sorted(issues, key=spec_registry.issue_sort_key)
    assert all(issue.level == "error" for issue in issues)
    assert spec_registry.validate_model(record, registries=REGISTRIES) == issues


def test_load_models_reads_canonical_files_and_skips_sample(tmp_path):
    """load_models() 只读 android.jsonl / ios.jsonl；sample.*.jsonl 默认不进池。"""
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    (models_dir / "android.jsonl").write_text(
        json.dumps({"id": "android:test:canonical"}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (models_dir / "ios.jsonl").write_text(
        json.dumps({"id": "ios:test:canonical"}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (models_dir / "sample.android.jsonl").write_text(
        json.dumps({"id": "android:test:sample"}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    loaded = spec_registry.load_models(specs_root=tmp_path)
    assert [record["id"] for record in loaded] == [
        "android:test:canonical",
        "ios:test:canonical",
    ]

    explicit = spec_registry.load_models(
        [models_dir / "sample.android.jsonl"], specs_root=tmp_path
    )
    assert [record["id"] for record in explicit] == ["android:test:sample"]

    # 默认加载 = 规范文件 android.jsonl + ios.jsonl 的全部记录（S2 产出后可能包含与
    # 样例同型号的真实记录，所以只对比「来源文件」，不对比 id 是否重叠）。
    expected_ids: list[str] = []
    for file_name in spec_registry.MODEL_FILE_NAMES:
        canonical = SPECS_ROOT / "models" / file_name
        if canonical.is_file():
            expected_ids.extend(
                record["id"] for record in spec_registry.read_jsonl(canonical)
            )
    assert [record["id"] for record in spec_registry.load_models()] == expected_ids


def test_load_shells_and_versions(tmp_path):
    """load_shells / load_versions 按文件名去后缀返回文档，缺目录返回空 dict。"""
    (tmp_path / "shells").mkdir()
    (tmp_path / "versions").mkdir()
    (tmp_path / "shells" / "wechat.json").write_text(
        json.dumps({"id": "wechat.android"}, ensure_ascii=False), encoding="utf-8"
    )
    (tmp_path / "versions" / "wechat.json").write_text(
        json.dumps(VERSION_DOC, ensure_ascii=False), encoding="utf-8"
    )

    shells = spec_registry.load_shells(tmp_path)
    versions = spec_registry.load_versions(tmp_path)
    assert list(shells) == ["wechat"]
    assert shells["wechat"]["id"] == "wechat.android"
    assert list(versions) == ["wechat"]
    assert versions["wechat"]["app"] == "wechat"
    assert spec_registry.load_shells(tmp_path / "missing") == {}


def test_load_registries_reads_documented_paths(tmp_path):
    """Registries 从 specs/os 与 specs/hardware 读表，访问器按约定归一化。"""
    (tmp_path / "os").mkdir()
    (tmp_path / "hardware").mkdir()
    (tmp_path / "os" / "sdk_map.json").write_text(
        json.dumps({"15": 35, "16": 36}), encoding="utf-8"
    )
    (tmp_path / "os" / "build_prefix_family.json").write_text(
        json.dumps({"Xiaomi": {"15": ["A"], "16": ["B"]}}), encoding="utf-8"
    )
    (tmp_path / "os" / "min_sdk_matrix.json").write_text(
        json.dumps({"16": {"chrome_min": 130}}), encoding="utf-8"
    )
    (tmp_path / "hardware" / "density_buckets.json").write_text(
        json.dumps({"160": 1.0, "480": 3.0}), encoding="utf-8"
    )
    (tmp_path / "hardware" / "soc_gpu.json").write_text(
        json.dumps({"Kirin 9000S": {"gpus": ["Maleoon 910"]}}), encoding="utf-8"
    )

    registries = spec_registry.load_registries(tmp_path)
    assert registries.missing() == ()
    assert registries.sdk_for("15") == 35
    assert registries.sdk_for("17") is None
    assert registries.prefixes_for("Xiaomi", "15") == ("A",)
    assert registries.prefixes_for("xiaomi", "16.0") == ("B",)
    assert registries.prefixes_for("HUAWEI", "15") is None
    assert registries.chrome_min_for("16") == 130
    assert registries.chrome_min_for("12") is None
    assert registries.dpr_for_dpi(480) == 3.0
    assert registries.dpr_for_dpi(440) is None
    assert registries.dpr_buckets() == (1.0, 3.0)
    assert registries.gpus_for("Kirin 9000S") == ("Maleoon 910",)
    assert registries.gpus_for("kirin 9000s") == ("Maleoon 910",)
    assert registries.gpus_for("A17 Pro") is None


def test_read_jsonl_reports_line_number(tmp_path):
    """JSONL 解析失败带行号，方便定位坏记录。"""
    path = tmp_path / "models.jsonl"
    path.write_text('{"id": "ok"}\n{not json}\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r":2:"):
        spec_registry.read_jsonl(path)


def test_default_specs_root_points_at_repo(monkeypatch):
    """默认 specs 根 = 仓库内 specs/，KUNKUN_SPECS_ROOT 可覆盖。"""
    monkeypatch.delenv("KUNKUN_SPECS_ROOT", raising=False)
    assert spec_registry.default_specs_root() == SPECS_ROOT
    monkeypatch.setenv("KUNKUN_SPECS_ROOT", str(SPECS_ROOT))
    assert spec_registry.default_specs_root() == SPECS_ROOT


# ---------------------------------------------------------------------------
# S1b：鸿蒙平台 / 无型号记录 / 壳 requires / Chrome 区间作用域
# ---------------------------------------------------------------------------


def _shell(shells_doc: dict, shell_id: str) -> dict:
    for shell in shells_doc["shells"]:
        if shell["id"] == shell_id:
            return shell
    raise AssertionError(f"缺少壳 {shell_id}")


def _variant(build_id=None) -> dict:
    return {
        "version": "12",
        "sdk_int": None,
        "weight": 1.0,
        "build": {
            "id": build_id,
            "incremental": None,
            "security_patch": None,
            "fingerprint": None,
        },
    }


HARMONYOS_MODEL = {
    "id": "harmonyos:huawei:aln-al00",
    "platform": "harmonyos",
    "identity": {
        "manufacturer": "HUAWEI",
        "brand": "HUAWEI",
        "model": "ALN-AL00",
        "marketname": "HUAWEI Mate 60 Pro",
        "device": "ALN",
        "product": "ALN-AL00",
    },
    "os": {
        "support": {"min_version": "12", "max_version": "14"},
        "variants": [
            {
                "version": "12",
                "sdk_int": None,
                "weight": 0.6,
                "build": {
                    "id": None,
                    "incremental": None,
                    "security_patch": None,
                    "fingerprint": None,
                },
            },
            {
                "version": "14",
                "sdk_int": None,
                "weight": 0.4,
                "build": {
                    "id": None,
                    "incremental": None,
                    "security_patch": None,
                    "fingerprint": None,
                },
            },
        ],
    },
    "display": {
        "physical": {"width_px": None, "height_px": None, "density_dpi": None},
        "css": {"width": None, "height": None, "pixel_ratio": None},
        "form_factor": "phone",
        "vendor_overrides": {"status_bar_px": None, "density_scale": None},
    },
    "soc": {"chipset": "Kirin 9000S", "model": None, "gpu": None, "gpu_vendor": None},
    "webgl": {
        "renderer": None,
        "vendor": None,
        "angle_renderer": None,
        "max_texture_size": None,
    },
    "evidence": {"level": "imported", "fields": ["identity.model"]},
    "sources": [
        {
            "source": "plan_sample",
            "ref": "docs/plans/2026-11-25-kunkun-device-spec-registry-plan.md#十一",
            "sha256": None,
            "fetched_at": None,
            "url": None,
            "license": None,
        }
    ],
    "tags": [],
    "notes": "夹具：鸿蒙记录（platform=harmonyos），版本保留 UA 原值，规格字段为 null。",
}

HARMONYOS_LEGACY_MODEL = {
    **HARMONYOS_MODEL,
    "id": "harmonyos:huawei:hmos-6-1",
    "os": {
        "support": {"min_version": "6.0", "max_version": "6.1"},
        "variants": [
            {
                "version": "6.1",
                "sdk_int": None,
                "weight": 1.0,
                "build": {
                    "id": None,
                    "incremental": None,
                    "security_patch": None,
                    "fingerprint": None,
                },
            }
        ],
    },
    "notes": "夹具：鸿蒙 UA 原值含小数（6.1），不得按 Android 整数版本推断。",
}

GENERIC_IOS_MODEL = {
    "id": "ios:apple:iphone-generic",
    "platform": "ios",
    "identity": {
        "manufacturer": "Apple",
        "brand": "Apple",
        "model": None,
        "family": "iphone-generic",
        "marketname": None,
        "device": None,
        "product": None,
    },
    "os": {
        "support": {"min_version": "17.0", "max_version": "18.7"},
        "variants": [
            {
                "version": "18.7",
                "sdk_int": None,
                "weight": 1.0,
                "build": {
                    "id": None,
                    "incremental": None,
                    "security_patch": None,
                    "fingerprint": None,
                },
            }
        ],
    },
    "display": {
        "physical": {"width_px": None, "height_px": None, "density_dpi": None},
        "css": {"width": None, "height": None, "pixel_ratio": None},
        "form_factor": "phone",
        "vendor_overrides": {"status_bar_px": None, "density_scale": None},
    },
    "soc": {"chipset": None, "model": None, "gpu": None, "gpu_vendor": None},
    "webgl": {
        "renderer": None,
        "vendor": None,
        "angle_renderer": None,
        "max_texture_size": None,
    },
    "evidence": {"level": "imported", "fields": []},
    "sources": [
        {
            "source": "plan_sample",
            "ref": "docs/plans/2026-11-25-kunkun-device-spec-registry-plan.md#十一",
            "sha256": None,
            "fetched_at": None,
            "url": None,
            "license": None,
        }
    ],
    "tags": [],
    "notes": "夹具：无型号 iOS 记录（identity.model=null + family=iphone-generic），不是错误。",
}


@pytest.mark.parametrize(
    "fixture",
    [HARMONYOS_MODEL, HARMONYOS_LEGACY_MODEL],
    ids=["harmonyos-android12", "harmonyos-6.1"],
)
def test_harmonyos_record_passes_schema_and_validator(fixture):
    """鸿蒙记录：platform=harmonyos、版本保留 UA 原值、规格字段可为 null。"""
    schema = spec_registry.load_schema("model")
    assert spec_registry.validate_against_schema(fixture, schema) == []
    assert spec_registry.validate_model(fixture) == []
    versions = [variant["version"] for variant in fixture["os"]["variants"]]
    if fixture is HARMONYOS_LEGACY_MODEL:
        assert versions == ["6.1"]
    else:
        assert versions == ["12", "14"]


def test_generic_ios_record_passes_schema_and_validator():
    """identity.model=null（配 family）是合法的无型号记录，不是 error。"""
    schema = spec_registry.load_schema("model")
    assert spec_registry.validate_against_schema(GENERIC_IOS_MODEL, schema) == []
    assert spec_registry.validate_model(GENERIC_IOS_MODEL) == []
    codes = {issue.code for issue in spec_registry.validate_model(GENERIC_IOS_MODEL)}
    assert "identity.missing_value" not in codes
    assert "identity.invalid_model" not in codes


def test_generic_model_skips_device_apple_but_keeps_os_version():
    """无型号记录跳过 Device/Apple 比对，但平台/系统版本一致性照常校验。"""
    good_ua = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 "
        "Device/Apple(iPhone 18 Pro) NetType/WIFI"
    )
    # Device/Apple(iPhone 18 Pro) 与空 marketname 不一致，但 model 为空 → 跳过
    assert spec_registry.validate_ua(GENERIC_IOS_MODEL, good_ua) == []
    assert spec_registry.validate_model(GENERIC_IOS_MODEL, ua_samples=(good_ua,)) == []

    wrong_os_ua = good_ua.replace("18_7", "17_2")
    codes = [
        issue.code
        for issue in spec_registry.validate_ua(GENERIC_IOS_MODEL, wrong_os_ua)
    ]
    assert codes == ["ua.os_version_not_in_variants"]


def test_chrome_matrix_scope_parameter():
    """applies_chrome_matrix=False 时不套用系统浏览器下限；默认仍生效（t9 反例）。"""
    registry = spec_registry.Registries(min_sdk_matrix={"16": 130})
    xiaomi = _sample_by_id("android:xiaomi:24117rk2cc")
    old_chrome_ua = WECHAT_ANDROID_UA.replace(
        "Chrome/146.0.7680.178", "Chrome/120.0.6099.144"
    )
    default_codes = [
        issue.code
        for issue in spec_registry.validate_ua(
            xiaomi, old_chrome_ua, registries=registry
        )
    ]
    assert default_codes == ["ua.chrome_below_min_sdk"]
    assert (
        spec_registry.validate_ua(
            xiaomi,
            old_chrome_ua,
            registries=registry,
            applies_chrome_matrix=False,
        )
        == []
    )
    assert (
        spec_registry.validate_model(
            xiaomi,
            registries=registry,
            ua_samples=(old_chrome_ua,),
            applies_chrome_matrix=False,
        )
        == []
    )


def test_shell_requires_and_chrome_scope_declarations():
    """壳文件声明了 requires / applies_chrome_matrix，且取值符合计划书用途。"""
    shells = spec_registry.load_shells(SPECS_ROOT)
    qq_android = _shell(shells["qq"], "qq.android")
    qq_ios = _shell(shells["qq"], "qq.ios")
    assert "display" in qq_android["requires"]
    assert "model" in qq_ios["requires"]
    for shell_id, file_name in (
        ("wechat.ios", "wechat"),
        ("soul.ios", "soul"),
    ):
        assert "model" not in _shell(shells[file_name], shell_id)["requires"]
    for file_name in ("wechat", "qq", "soul"):
        for shell in shells[file_name]["shells"]:
            assert shell["applies_chrome_matrix"] is False
    for file_name, shell_id in (
        ("browser", "browser.android"),
        ("browser", "safari.ios"),
        ("webview", "webview.android"),
    ):
        assert _shell(shells[file_name], shell_id)["applies_chrome_matrix"] is True


def test_check_shell_requires_rejects_missing_display():
    """QQ Android 需要 display：physical 缺 width 时返回可定位的 requires_unsatisfied。"""
    shells = spec_registry.load_shells(SPECS_ROOT)
    shell = _shell(shells["qq"], "qq.android")
    model = copy.deepcopy(_sample_by_id("android:xiaomi:24117rk2cc"))
    assert spec_registry.check_shell_requires(shell, model, variant_index=1) == []

    model["display"]["physical"]["width_px"] = None
    issues = spec_registry.check_shell_requires(shell, model, variant_index=1)
    assert [issue.code for issue in issues] == ["shell.requires_unsatisfied"]
    assert issues[0].path == "$.display"
    assert "display.physical.width_px" in issues[0].message

    # 选中变体没有 build.id 时也会被 build 需求拦住
    model["display"]["physical"]["width_px"] = 1220
    model["os"]["variants"][1]["build"]["id"] = None
    issues = spec_registry.check_shell_requires(shell, model, variant_index=1)
    assert [issue.code for issue in issues] == ["shell.requires_unsatisfied"]
    assert issues[0].path == "$.os.variants"


def test_check_shell_requires_generic_ios_shells():
    """QQ iOS 需要 model，微信/灵魂 iOS 不需要 model。"""
    shells = spec_registry.load_shells(SPECS_ROOT)
    qq_issues = spec_registry.check_shell_requires(
        _shell(shells["qq"], "qq.ios"), GENERIC_IOS_MODEL
    )
    assert len(qq_issues) == 2
    assert {issue.code for issue in qq_issues} == {"shell.requires_unsatisfied"}
    assert {issue.path for issue in qq_issues} == {"$.identity.model", "$.display"}
    for file_name, shell_id in (("wechat", "wechat.ios"), ("soul", "soul.ios")):
        assert (
            spec_registry.check_shell_requires(
                _shell(shells[file_name], shell_id), GENERIC_IOS_MODEL
            )
            == []
        )


def test_validate_shell_checks_requires_against_models():
    """validate_shell(models=…) 按 requires 拒绝缺规格的机型（同平台才比对）。"""
    shells = spec_registry.load_shells(SPECS_ROOT)
    model = copy.deepcopy(_sample_by_id("android:xiaomi:24117rk2cc"))
    assert spec_registry.validate_shell(shells["qq"], models=[model]) == []

    model["display"]["physical"]["width_px"] = None
    issues = spec_registry.validate_shell(shells["qq"], models=[model])
    assert [issue.code for issue in issues] == ["shell.requires_unsatisfied"]
    assert issues[0].path.startswith("$.models[")


def test_validate_round_checks_requires():
    """validate_round 按 pick 的 shell_id + models 检查该轮 variant 是否满足 requires。"""
    shells = spec_registry.load_shells(SPECS_ROOT)
    model_id = "android:xiaomi:24117rk2cc"
    model = copy.deepcopy(_sample_by_id(model_id))
    picks = [
        {
            "device_id": "dev-0001",
            "model_id": model_id,
            "variant_index": 1,
            "shell_id": "qq.android",
        }
    ]
    assert (
        spec_registry.validate_round(
            picks, models={model_id: model}, shells=shells["qq"]
        )
        == []
    )

    model["display"]["physical"]["width_px"] = None
    issues = spec_registry.validate_round(
        picks, models={model_id: model}, shells=shells["qq"]
    )
    assert [issue.code for issue in issues] == ["shell.requires_unsatisfied"]
    assert issues[0].path == "$[0].display"


def test_invalid_shell_requires_declaration():
    """requires 取值非法 / 重复、applies_chrome_matrix 非布尔：schema 与校验器都拦。"""
    document = copy.deepcopy(SHELL_DOC)
    document["requires"] = ["screen", "screen"]
    document["applies_chrome_matrix"] = "yes"
    schema_issues = spec_registry.validate_against_schema(
        document, spec_registry.load_schema("shell")
    )
    assert schema_issues, "schema 应拦住非法的 requires / applies_chrome_matrix"
    codes = [issue.code for issue in spec_registry.validate_shell(document)]
    assert "shell.requires_invalid" in codes
    assert "shell.applies_chrome_matrix_invalid" in codes


# ---------------------------------------------------------------------------
# S1c：hex 是微信专属字段（QQ/Soul 的 hex=null 表示「不适用」）
# ---------------------------------------------------------------------------


def test_wechat_missing_hex_still_warns():
    """wechat 池缺 hex（null 或省略 key）仍产生 version.hex_missing（t9 第 10 反例不削弱）。"""
    schema = spec_registry.load_schema("version")
    base_entry = {"ver": "8.0.74.3120", "xweb": "1460093", "mmwebsdk": "20260502"}
    for entry in (dict(base_entry), {**base_entry, "hex": None}):
        document = {
            "schema_version": 1,
            "app": "wechat",
            "android": {"pool": [entry], "ratio": {"8.0.74.3120": 1.0}},
        }
        assert spec_registry.validate_against_schema(document, schema) == []
        issues = spec_registry.validate_version(document)
        assert [issue.code for issue in issues] == ["version.hex_missing"]
        assert issues[0].level == "warning"
        assert issues[0].path == "$.android.pool[0].hex"


def test_qq_and_soul_hex_is_not_applicable():
    """QQ/Soul 的 hex=null / 省略 key 是「不适用」，不产生任何 issue。"""
    schema = spec_registry.load_schema("version")
    documents = {
        "qq": {
            "schema_version": 1,
            "app": "qq",
            "android": {
                "pool": [
                    {
                        "ver": "9.2.27.31300",
                        "hex": None,
                        "build": "12160",
                        "appid": "537323309",
                    }
                ],
                "ratio": {"9.2.27.31300": 1.0},
            },
            "iphone": {
                "pool": [{"ver": "9.2.85.609", "appid": "537350334"}],
                "ratio": {"9.2.85.609": 1.0},
            },
        },
        "soul": {
            "schema_version": 1,
            "app": "soul",
            "android": {
                "pool": [{"ver": "6.38.0", "hex": None}],
                "ratio": {"6.38.0": 1.0},
            },
            "iphone": {
                "pool": [{"ver": "6.38.0"}],
                "ratio": {"6.38.0": 1.0},
            },
        },
    }
    for name, document in documents.items():
        assert spec_registry.validate_against_schema(document, schema) == []
        assert spec_registry.validate_version(document) == [], name


def test_duplicate_hex_only_checked_for_wechat():
    """duplicate_hex 只在 wechat 池生效；QQ 不因为 hex 撞车被报。"""
    wechat = {
        "schema_version": 1,
        "app": "wechat",
        "android": {
            "pool": [
                {"ver": "8.0.74.3120", "hex": "0x28004A36"},
                {"ver": "8.0.73.3060", "hex": "0x28004A36"},
            ],
            "ratio": {"8.0.74.3120": 0.5, "8.0.73.3060": 0.5},
        },
    }
    codes = [issue.code for issue in spec_registry.validate_version(wechat)]
    assert "version.duplicate_hex" in codes

    qq = {
        "schema_version": 1,
        "app": "qq",
        "android": {
            "pool": [
                {"ver": "9.2.27.31300", "hex": "0x28004A36", "build": "12160"},
                {"ver": "9.2.85.35550", "hex": "0x28004A36", "build": "13860"},
            ],
            "ratio": {"9.2.27.31300": 0.5, "9.2.85.35550": 0.5},
        },
    }
    assert spec_registry.validate_version(qq) == []


def test_loaded_qq_soul_pools_have_zero_hex_noise():
    """真实 specs/versions/*.json：QQ / Soul 全池 validate_version 为 0 issue。"""
    versions = spec_registry.load_versions(SPECS_ROOT)
    if not versions:
        pytest.skip("specs/versions 尚未产出（t14/t5）")
    for name in ("qq", "soul"):
        if name in versions:
            assert spec_registry.validate_version(versions[name]) == [], name


# ---------------------------------------------------------------------------
# S1d：Chrome×Android 双向区间（F1 收口）
# ---------------------------------------------------------------------------

CHROME_RANGE = spec_registry.Registries(
    min_sdk_matrix={
        "8": {"chrome_min": 85},
        "9": 90,
        "10": {"chrome_min": 92, "chrome_max": 143},
        "16": {"chrome_min": 130, "chrome_max": 149},
    }
)

ANDROID10_UA_PREFIX = (
    "Mozilla/5.0 (Linux; Android 10; 24117RK2CC Build/AP3A.240617.008; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 "
)


def _android10_model() -> dict:
    model = copy.deepcopy(_sample_by_id("android:xiaomi:24117rk2cc"))
    variant = copy.deepcopy(model["os"]["variants"][0])
    variant["version"] = "10"
    variant["weight"] = 1.0
    model["os"]["support"] = {"min_version": "10", "max_version": "10"}
    model["os"]["variants"] = [variant]
    return model


def _chrome_ua(chrome_major: int) -> str:
    return (
        ANDROID10_UA_PREFIX
        + "Chrome/"
        + str(chrome_major)
        + ".0.0.0 Mobile Safari/537.36"
    )


def test_chrome_range_accessors():
    """chrome_min_for 签名不变；chrome_max_for / chrome_range_for 兼容数字与区间形态。"""
    assert CHROME_RANGE.chrome_min_for("10") == 92
    assert CHROME_RANGE.chrome_max_for("10") == 143
    assert CHROME_RANGE.chrome_range_for("10") == (92, 143)

    assert CHROME_RANGE.chrome_min_for("9") == 90  # 旧数字形态仍按下限
    assert CHROME_RANGE.chrome_max_for("9") is None  # 数字形态无上限
    assert CHROME_RANGE.chrome_range_for("9") == (90, None)

    assert CHROME_RANGE.chrome_min_for("8") == 85
    assert CHROME_RANGE.chrome_max_for("8") is None  # 区间形态缺 chrome_max
    assert CHROME_RANGE.chrome_range_for("8") == (85, None)

    assert CHROME_RANGE.chrome_range_for("7") is None  # 未登记版本
    assert CHROME_RANGE.chrome_range_for(None) is None
    assert spec_registry.Registries().chrome_range_for("10") is None  # 缺表不臆造


def test_chrome_range_equal_max_passes():
    """Chrome 恰好等于上限：通过（上限是闭区间）。"""
    model = _android10_model()
    assert (
        spec_registry.validate_ua(
            model, _chrome_ua(143), registries=CHROME_RANGE, applies_chrome_matrix=True
        )
        == []
    )


def test_chrome_range_above_max_is_blocked():
    """Chrome 超出上限：ua.chrome_above_max_sdk（error，path=$）。"""
    model = _android10_model()
    for chrome_major in (144, 148):
        issues = spec_registry.validate_ua(
            model,
            _chrome_ua(chrome_major),
            registries=CHROME_RANGE,
            applies_chrome_matrix=True,
        )
        assert [issue.code for issue in issues] == ["ua.chrome_above_max_sdk"]
        assert issues[0].level == "error"
        assert issues[0].path == "$"
        assert "上限" in issues[0].message


def test_chrome_range_missing_max_skips_upper_check():
    """缺 chrome_max（区间缺省 / 旧数字形态）时不判上限，不编默认值。"""
    model = _android10_model()
    for table in ({"10": {"chrome_min": 92}}, {"10": 92}):
        registry = spec_registry.Registries(min_sdk_matrix=table)
        assert registry.chrome_max_for("10") is None
        assert (
            spec_registry.validate_ua(
                model, _chrome_ua(148), registries=registry, applies_chrome_matrix=True
            )
            == []
        )


def test_chrome_legacy_numeric_value_still_checks_lower_bound():
    """旧数字形态的第 10 版仍只按下限拦（91 拦、92 过）。"""
    registry = spec_registry.Registries(min_sdk_matrix={"10": 92})
    model = _android10_model()
    codes = [
        issue.code
        for issue in spec_registry.validate_ua(
            model, _chrome_ua(91), registries=registry, applies_chrome_matrix=True
        )
    ]
    assert codes == ["ua.chrome_below_min_sdk"]
    assert (
        spec_registry.validate_ua(
            model, _chrome_ua(92), registries=registry, applies_chrome_matrix=True
        )
        == []
    )


def test_android10_chrome148_is_blocked_by_range():
    """A8 字面样例：Android 10 + Chrome/148 在区间 fixture 下被上限拦。"""
    codes = [
        issue.code
        for issue in spec_registry.validate_ua(
            _android10_model(),
            _chrome_ua(148),
            registries=CHROME_RANGE,
            applies_chrome_matrix=True,
        )
    ]
    assert codes == ["ua.chrome_above_max_sdk"]


def test_chrome_matrix_skipped_for_app_embedded_shell():
    """App 内嵌壳（微信/QQ/灵魂）不套区间：Android 10 + Chrome/148 不报。"""
    shells = spec_registry.load_shells(SPECS_ROOT)
    wechat_shell = _shell(shells["wechat"], "wechat.android")
    assert wechat_shell["applies_chrome_matrix"] is False
    wechat_ua = _chrome_ua(148) + " MicroMessenger/8.0.74.3120(0x28004A36)"
    assert (
        spec_registry.validate_ua(
            _android10_model(),
            wechat_ua,
            registries=CHROME_RANGE,
            applies_chrome_matrix=wechat_shell["applies_chrome_matrix"],
        )
        == []
    )


def test_chrome_matrix_applied_for_system_browser_shell():
    """系统浏览器壳套区间：Android 10 + Chrome/148 被上限拦。"""
    shells = spec_registry.load_shells(SPECS_ROOT)
    browser_shell = _shell(shells["browser"], "browser.android")
    assert browser_shell["applies_chrome_matrix"] is True
    codes = [
        issue.code
        for issue in spec_registry.validate_ua(
            _android10_model(),
            _chrome_ua(148),
            registries=CHROME_RANGE,
            applies_chrome_matrix=browser_shell["applies_chrome_matrix"],
        )
    ]
    assert codes == ["ua.chrome_above_max_sdk"]


def test_validate_model_threads_chrome_range_and_scope():
    """validate_model(ua_samples=…) 同样支持上限与 applies_chrome_matrix 开关。"""
    model = _android10_model()
    user_agent = _chrome_ua(148)
    codes = [
        issue.code
        for issue in spec_registry.validate_model(
            model, registries=CHROME_RANGE, ua_samples=(user_agent,)
        )
    ]
    assert codes == ["ua.chrome_above_max_sdk"]
    assert (
        spec_registry.validate_model(
            model,
            registries=CHROME_RANGE,
            ua_samples=(user_agent,),
            applies_chrome_matrix=False,
        )
        == []
    )


# ---------------------------------------------------------------------------
# S1e：vendor_overrides.font_scale 与 evidence.level=observed（t16 追加）
# ---------------------------------------------------------------------------


def test_vendor_overrides_font_scale_is_optional_and_validated():
    """font_scale 可选 number|null：旧记录合法，数字合法，字符串/负数被拦。"""
    schema = spec_registry.load_schema("model")
    model = copy.deepcopy(_sample_by_id("android:xiaomi:24117rk2cc"))

    # 缺省（S2 记录没有该键）合法
    assert "font_scale" not in model["display"]["vendor_overrides"]
    assert spec_registry.validate_against_schema(model, schema) == []
    assert spec_registry.validate_model(model) == []

    # 观测值合法
    model["display"]["vendor_overrides"]["font_scale"] = 1.0625
    assert spec_registry.validate_against_schema(model, schema) == []
    assert spec_registry.validate_model(model) == []

    # 字符串类型：schema 与校验器都要拦
    model["display"]["vendor_overrides"]["font_scale"] = "1.0625"
    assert spec_registry.validate_against_schema(model, schema)
    codes = [issue.code for issue in spec_registry.validate_model(model)]
    assert "display.vendor_overrides_invalid" in codes

    # 负数也要拦
    model["display"]["vendor_overrides"]["font_scale"] = -0.1
    assert spec_registry.validate_against_schema(model, schema)
    assert "display.vendor_overrides_invalid" in [
        issue.code for issue in spec_registry.validate_model(model)
    ]


def test_evidence_level_observed_is_accepted():
    """evidence.level 新增 observed：通过；derived/imported 保持兼容；template 仍告警。"""
    schema = spec_registry.load_schema("model")
    assert "observed" in spec_registry.EVIDENCE_LEVELS
    assert "observed" in spec_registry.PRODUCTION_EVIDENCE_LEVELS
    assert "template" not in spec_registry.PRODUCTION_EVIDENCE_LEVELS
    assert "conflict" not in spec_registry.PRODUCTION_EVIDENCE_LEVELS

    for level in ("observed", "imported", "derived"):
        model = copy.deepcopy(_sample_by_id("android:xiaomi:24117rk2cc"))
        model["evidence"]["level"] = level
        assert spec_registry.validate_against_schema(model, schema) == [], level
        issues = spec_registry.validate_model(model)
        assert [issue for issue in issues if issue.level == "error"] == [], level

    template_model = copy.deepcopy(_sample_by_id("android:xiaomi:24117rk2cc"))
    template_model["evidence"]["level"] = "template"
    codes = [issue.code for issue in spec_registry.validate_model(template_model)]
    assert "evidence.template_not_production" in codes

    invalid_model = copy.deepcopy(_sample_by_id("android:xiaomi:24117rk2cc"))
    invalid_model["evidence"]["level"] = "guessed"
    assert spec_registry.validate_against_schema(invalid_model, schema)
    assert "evidence.invalid_level" in [
        issue.code for issue in spec_registry.validate_model(invalid_model)
    ]


def test_qq_embedded_shell_not_subject_to_chrome_range():
    """QQ 内嵌壳 applies_chrome_matrix=false：Chrome/121 不因系统矩阵被误报。"""
    shells = spec_registry.load_shells(SPECS_ROOT)
    qq_shell = _shell(shells["qq"], "qq.android")
    assert qq_shell["applies_chrome_matrix"] is False
    user_agent = (
        "Mozilla/5.0 (Linux; Android 16; 24117RK2CC Build/BP2A.250605.015; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/121.0.6167.71 "
        "MQQBrowser/6.2 TBS/047501 Mobile Safari/537.36 V1_AND_SQ_9.2.27_12160_YYB_D "
        "QQ/9.2.27.31300 NetType/WIFI Pixel/1220"
    )
    model = _sample_by_id("android:xiaomi:24117rk2cc")
    assert (
        spec_registry.validate_ua(
            model,
            user_agent,
            registries=CHROME_RANGE,
            applies_chrome_matrix=qq_shell["applies_chrome_matrix"],
        )
        == []
    )
    # 反证：如果误把内嵌壳当系统浏览器，Chrome/121 会低于 Android 16 的下限 130。
    codes = [
        issue.code
        for issue in spec_registry.validate_ua(
            model, user_agent, registries=CHROME_RANGE, applies_chrome_matrix=True
        )
    ]
    assert codes == ["ua.chrome_below_min_sdk"]


def test_browser_and_webview_version_pools_pass_schema_and_validator():
    """browser/webview 池纳入 schema 与 validate_version：通用项通过、不要求 hex/appid。"""
    schema = spec_registry.load_schema("version")
    versions = spec_registry.load_versions(SPECS_ROOT)
    for name in ("browser", "webview"):
        document = versions[name]
        assert document["app"] == name
        assert spec_registry.validate_against_schema(document, schema) == [], name
        assert spec_registry.validate_version(document) == [], name


def test_browser_pool_malformed_chrome_version_is_rejected():
    """browser 池的 chrome_version 必须是完整版本串；不要求 hex/appid。"""
    schema = spec_registry.load_schema("version")
    document = copy.deepcopy(spec_registry.load_versions(SPECS_ROOT)["browser"])
    document["android"]["pool"][0]["chrome_version"] = "97"
    assert spec_registry.validate_against_schema(document, schema)
    codes = [issue.code for issue in spec_registry.validate_version(document)]
    assert "version.linkage_invalid" in codes


def test_browser_shell_declares_chrome_from_pool_rule():
    """壳 invariants 明确 Chrome 主版本以池为准（browser/webview）。"""
    shells = spec_registry.load_shells(SPECS_ROOT)
    for name, shell_id in (
        ("browser", "browser.android"),
        ("webview", "webview.android"),
    ):
        shell = _shell(shells[name], shell_id)
        invariant_ids = [item["id"] for item in shell.get("invariants", [])]
        assert "chrome-from-pool" in invariant_ids
        assert "版本池" in str(shell.get("notes") or "")
