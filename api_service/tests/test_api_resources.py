"""api_service 资源路由单元测试（计划书 4.6 / 5.1 / 5.2 / 9.2 节）。

覆盖验收口径：

- GET /api/v1/devices/stats：各模式数量/Android-iPhone 比例/版本分布、?mode= 过滤、
  ?include=ua 明细（需 devices:read）、设备池为空 -> 409 device_pool_empty；
- POST /api/v1/devices/preview：选择结果与 device_config.select_devices_for_mode 一致、
  不启动浏览器（无 playwright / 无 session 模块）、不消耗 random 随机序列；
- POST /api/v1/proxies/test：成功形状 {ok, outbound_ip, latency_ms, error}、
  网络失败与异常一律结构化 409 proxy_unreachable（绝不 500）、口令与代理 Key 脱敏；
- GET /api/v1/config：白名单 12 键 + 服务配置，响应全文没有 sk-、代理口令与 /Users/，
  不存在 setting.ini 时安全降级，且任何请求都不写 setting.ini；
- scope 校验：devices:read / proxies:test / config:read 缺一即 403 forbidden_scope；
- OpenAPI：四个真实资源端点齐全（T14 起已无任何占位路由）。
"""

from __future__ import annotations

import json
import random
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api_service import storage
from api_service.auth import generate_api_token, hash_token, make_salt, token_prefix_of
from api_service.config import API_VERSION, APISettings
from api_service.main import create_app
from api_service.routers import resources as resources_module
from libs.device_config import select_devices_for_mode

#: 统一信封必备字段（计划书 5.1 节）
ENVELOPE_KEYS = {"code", "message", "err_code", "data", "request_id"}

# --------------------------------------------------------------------------- #
# 合成设备库与合成 setting.ini（测试不依赖真实 2500 条设备库）
# --------------------------------------------------------------------------- #

WECHAT_ANDROID_UA_1 = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Mobile Safari/537.36 MicroMessenger/8.0.73(0x28004957) "
    "NetType/4G Language/zh_CN"
)
WECHAT_ANDROID_UA_2 = (
    "Mozilla/5.0 (Linux; Android 13; SM-S9110) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/118.0.0.0 Mobile Safari/537.36 MicroMessenger/8.0.72(0x28004857) "
    "NetType/WIFI Language/zh_CN"
)
WECHAT_IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.73(0x18004929) "
    "NetType/WIFI Language/zh_CN"
)
BROWSER_ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 13; SM-G991B) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/119.0.0.0 Mobile Safari/537.36"
)
QQ_ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 12; V2134A) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Version/4.0 Chrome/111.0.0.0 Mobile Safari/537.36 "
    "V1_AND_SQ_8.9.63_4188_YYB_D QQ/8.9.63.11175 NetType/WIFI"
)
SOUL_IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Mobile/15E148 SoulBegin-iOS-4.5.0-5G-SoulEnd"
)


def make_device(
    user_agent: str,
    *,
    platform: str = "Linux aarch64",
    version: str = "14",
    width: int = 393,
    height: int = 852,
    pixel_ratio: float = 2.75,
) -> dict[str, Any]:
    """构造一条最小设备记录（字段名与 js/DeviceDataDecode.json 一致）。"""
    return {
        "userAgent": user_agent,
        "platform": platform,
        "version": version,
        "width": width,
        "height": height,
        "pixelRatio": pixel_ratio,
    }


def device_config_payload() -> dict[str, Any]:
    """合成设备库：微信 2 Android + 1 iPhone，浏览器/QQ 各 1 Android，Soul 1 iPhone。"""
    return {
        "schemaVersion": 2,
        "modes": {
            "wechat": {
                "android": [
                    make_device(WECHAT_ANDROID_UA_1, version="14"),
                    make_device(WECHAT_ANDROID_UA_2, version="13", width=412, height=915),
                ],
                "iphone": [
                    make_device(
                        WECHAT_IPHONE_UA,
                        platform="iPhone",
                        version="17.0",
                        width=390,
                        height=844,
                        pixel_ratio=3.0,
                    )
                ],
            },
            "browser": {
                "android": [make_device(BROWSER_ANDROID_UA, version="13")],
                "iphone": [],
            },
            "qq": {"android": [make_device(QQ_ANDROID_UA, version="12")], "iphone": []},
            "soul": {
                "android": [],
                "iphone": [
                    make_device(
                        SOUL_IPHONE_UA,
                        platform="iPhone",
                        version="18.7",
                        width=390,
                        height=844,
                        pixel_ratio=3.0,
                    )
                ],
            },
        },
    }


def empty_device_config_payload() -> dict[str, Any]:
    """四个模式的设备池全部为空（用于 device_pool_empty 断言）。"""
    return {
        "schemaVersion": 2,
        "modes": {
            mode: {"android": [], "iphone": []}
            for mode in ("wechat", "browser", "qq", "soul")
        },
    }


#: 合成 setting.ini：白名单键 + 多个必须被脱敏的敏感键（代理口令/Key/绝对路径）
SETTING_INI_TEXT = """\
url = https://example.com/landing
proxyUrl = https://sch.example.com/api.html?action=get_ip&key=SECRETPROXYKEY123
proxyUrl2 = socks5://proxyuser:SECRETPROXYPASS@203.0.113.9:1080
visionApiKeys = sk-live-SECRETVISIONKEY
openWrtIP = /Users/crymang/Secret/openwrt
scanMode = wechat
taskCount = 3
lowCount = 1
highCount = 5
androidCount = 0.6
wifi = True
noProxy = False
enNetType = True
noEditWechatVer = True
captchaEnabled = 1
captchaRate = 0.75
simulateClickEnabled = 0
"""

#: 必须被脱敏的敏感键（只回键名，不回值）
SENSITIVE_INI_KEYS = {"url", "proxyUrl", "proxyUrl2", "visionApiKeys", "openWrtIP"}

#: 响应全文禁止出现的敏感串（计划书 9.2 节第 7 项"无泄密"）
FORBIDDEN_SNIPPETS = (
    "sk-",
    "SECRETPROXYKEY123",
    "SECRETPROXYPASS",
    "proxyuser",
    "SECRETVISIONKEY",
    "/Users/",
    "crymang",
    "example.com",
    "203.0.113.9",
)


def prepare_runtime(
    tmp_path: Path,
    *,
    device_payload: dict[str, Any] | None = None,
    ini_text: str | None = SETTING_INI_TEXT,
) -> APISettings:
    """在 tmp_path 造运行目录（设备库 + 可选 setting.ini），返回指向它的配置。"""
    payload = device_config_payload() if device_payload is None else device_payload
    (tmp_path / "DeviceDataDecode.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if ini_text is not None:
        (tmp_path / "setting.ini").write_text(ini_text, encoding="utf-8")
    return APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)


@contextmanager
def running_client(settings: APISettings) -> Iterator[TestClient]:
    """构造 app 并进入 lifespan（建表 + 引导 token），退出时释放 SQLite 连接。"""
    application = create_app(settings)
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            yield client
    finally:
        storage.close_connections()


def admin_headers(settings: APISettings) -> dict[str, str]:
    """读取首次启动写入的 admin token 并构造鉴权头。"""
    token = settings.token_file.read_text(encoding="utf-8").strip()
    assert token.startswith("kk_"), "引导 token 必须以 kk_ 开头"
    return {"Authorization": f"Bearer {token}"}


def scoped_headers(settings: APISettings, scopes: list[str]) -> dict[str, str]:
    """在库里登记一个受限 token 并返回鉴权头（用于 scope 校验）。"""
    token = generate_api_token()
    salt = make_salt()
    storage.create_api_token(
        name=f"test-{'-'.join(scopes)}",
        token_hash=hash_token(token, salt),
        salt=salt,
        token_prefix=token_prefix_of(token),
        scopes=scopes,
        db_path=settings.db_path,
    )
    return {"Authorization": f"Bearer {token}"}


def library_bytes(tmp_path: Path) -> bytes:
    """读取设备库原始字节（用于断言只读）。"""
    return (tmp_path / "DeviceDataDecode.json").read_bytes()


# --------------------------------------------------------------------------- #
# 1. GET /api/v1/devices/stats
# --------------------------------------------------------------------------- #


def test_devices_stats_aggregates_modes(tmp_path: Path) -> None:
    """默认只给聚合：各模式数量、Android/iPhone 比例、版本分布齐全（4.6 节）。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as client:
        response = client.get("/api/v1/devices/stats", headers=admin_headers(settings))

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    body = response.json()
    assert set(body) == ENVELOPE_KEYS
    assert body["code"] == 0
    assert body["err_code"] is None
    assert body["request_id"].startswith("req_")
    assert response.headers["X-Request-Id"] == body["request_id"]

    data = body["data"]
    assert data["total_devices"] == 6
    assert data["android"] == 4
    assert data["iphone"] == 2
    assert data["android_ratio"] == round(4 / 6, 4)
    assert data["iphone_ratio"] == round(2 / 6, 4)
    assert data["include_ua"] is False
    assert data["devices"] is None
    assert data["ua_total"] is None
    assert data["source_file"] == "DeviceDataDecode.json"  # 只有文件名，不含目录
    assert data["checked_at"]

    # 四个模式按 DEVICE_MODES 顺序全部出现，各自的字段齐全
    assert [item["mode"] for item in data["modes"]] == ["wechat", "browser", "qq", "soul"]
    by_mode = {item["mode"]: item for item in data["modes"]}
    assert by_mode["wechat"]["total"] == 3
    assert by_mode["wechat"]["android"] == 2
    assert by_mode["wechat"]["iphone"] == 1
    assert by_mode["wechat"]["android_ratio"] == round(2 / 3, 4)
    assert by_mode["wechat"]["wechat_versions"] == {"8.0.73": 2, "8.0.72": 1}
    assert by_mode["wechat"]["platform_versions"] == {"14": 1, "13": 1, "17.0": 1}
    assert by_mode["browser"]["total"] == 1 and by_mode["browser"]["iphone"] == 0
    assert by_mode["qq"]["total"] == 1
    assert by_mode["soul"]["total"] == 1 and by_mode["soul"]["android"] == 0
    # 浏览器/QQ/Soul 的 UA 没有 MicroMessenger，微信版本分布为空
    assert by_mode["browser"]["wechat_versions"] == {}
    assert by_mode["qq"]["wechat_versions"] == {}


def test_devices_stats_mode_filter_and_enum_validation(tmp_path: Path) -> None:
    """?mode= 只统计指定模式；非法 mode 是 422 invalid_spec。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as client:
        filtered = client.get(
            "/api/v1/devices/stats?mode=browser", headers=admin_headers(settings)
        )
        invalid = client.get(
            "/api/v1/devices/stats?mode=unknown-mode", headers=admin_headers(settings)
        )
        bad_include = client.get(
            "/api/v1/devices/stats?include=devices", headers=admin_headers(settings)
        )

    assert filtered.status_code == 200
    data = filtered.json()["data"]
    assert [item["mode"] for item in data["modes"]] == ["browser"]
    assert data["total_devices"] == 1
    assert data["android"] == 1 and data["iphone"] == 0

    assert invalid.status_code == 422
    assert invalid.json()["err_code"] == "invalid_spec"

    assert bad_include.status_code == 422
    bad_body = bad_include.json()
    assert bad_body["err_code"] == "invalid_spec"
    assert bad_body["data"]["fields"][0]["field"] == "include"


def test_devices_stats_include_ua_respects_limit(tmp_path: Path) -> None:
    """?include=ua 返回设备明细并按 limit 截断（默认 50，上限 200）。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as client:
        headers = admin_headers(settings)
        truncated = client.get("/api/v1/devices/stats?include=ua&limit=2", headers=headers)
        full = client.get("/api/v1/devices/stats?include=ua", headers=headers)
        alias = client.get(
            "/api/v1/devices/stats?include_ua=true&limit=2", headers=headers
        )

    assert truncated.status_code == 200
    data = truncated.json()["data"]
    assert data["include_ua"] is True
    assert data["ua_total"] == 6
    assert data["ua_returned"] == 2
    assert data["ua_truncated"] is True
    assert len(data["devices"]) == 2
    first = data["devices"][0]
    assert set(first) == {
        "id",
        "mode",
        "group",
        "index",
        "user_agent",
        "platform",
        "version",
        "width",
        "height",
        "pixel_ratio",
    }
    assert first["id"] == "dev_wechat_android_000"
    assert first["mode"] == "wechat" and first["group"] == "android"
    assert first["index"] == 0
    assert first["user_agent"] == WECHAT_ANDROID_UA_1
    assert first["pixel_ratio"] == pytest.approx(2.75)

    full_data = full.json()["data"]
    assert full_data["ua_returned"] == 6
    assert full_data["ua_truncated"] is False
    assert [row["id"] for row in full_data["devices"]][:3] == [
        "dev_wechat_android_000",
        "dev_wechat_android_001",
        "dev_wechat_iphone_000",
    ]

    # include_ua=true 是计划书 include=ua 的等价别名
    assert alias.status_code == 200
    assert alias.json()["data"]["ua_total"] == 6
    assert alias.json()["data"]["ua_returned"] == 2


def test_devices_stats_requires_devices_scope(tmp_path: Path) -> None:
    """缺 devices:read 时 403 forbidden_scope（基础统计与 include=ua 都拒绝）。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as client:
        headers = scoped_headers(settings, ["config:read"])
        aggregate = client.get("/api/v1/devices/stats", headers=headers)
        with_ua = client.get("/api/v1/devices/stats?include=ua", headers=headers)
        allowed = client.get(
            "/api/v1/devices/stats?include=ua",
            headers=scoped_headers(settings, ["devices:read"]),
        )

    assert aggregate.status_code == 403
    body = aggregate.json()
    assert body["err_code"] == "forbidden_scope"
    assert body["code"] == 403
    assert body["data"]["required_scopes"] == ["devices:read"]
    assert body["data"]["missing_scopes"] == ["devices:read"]

    assert with_ua.status_code == 403
    assert with_ua.json()["data"]["required_scopes"] == ["devices:read"]

    assert allowed.status_code == 200
    assert allowed.json()["data"]["ua_returned"] == 6


def test_devices_stats_empty_pool_returns_409(tmp_path: Path) -> None:
    """设备池为空 -> 409 device_pool_empty（计划书 5.1 节错误码表）。"""
    settings = prepare_runtime(tmp_path, device_payload=empty_device_config_payload())
    with running_client(settings) as client:
        headers = admin_headers(settings)
        everything = client.get("/api/v1/devices/stats", headers=headers)
        one_mode = client.get("/api/v1/devices/stats?mode=wechat", headers=headers)

    assert everything.status_code == 409
    body = everything.json()
    assert body["code"] == 409
    assert body["err_code"] == "device_pool_empty"
    assert body["data"]["hint"]
    assert body["request_id"].startswith("req_")
    assert "Traceback" not in everything.text

    assert one_mode.status_code == 409
    assert one_mode.json()["data"]["mode"] == "wechat"


# --------------------------------------------------------------------------- #
# 2. POST /api/v1/devices/preview
# --------------------------------------------------------------------------- #


def test_devices_preview_matches_select_devices_for_mode(tmp_path: Path) -> None:
    """预演结果与直接调用 select_devices_for_mode（同种子）完全一致。"""
    settings = prepare_runtime(tmp_path)
    config_file = tmp_path / "DeviceDataDecode.json"
    seed = 20260101

    random.seed(seed)
    expected_devices, expected_android = select_devices_for_mode(
        "wechat",
        3,
        0.5,
        str(config_file),
        android_wechat_ver="",
        iphone_wechat_ver="",
        net_type_wifi=True,
        no_edit_wechat_ver=False,
    )
    random.seed(seed)
    with running_client(settings) as client:
        response = client.post(
            "/api/v1/devices/preview",
            json={"scan_mode": "wechat", "task_count": 3, "android_ratio": 0.5},
            headers=admin_headers(settings),
        )

    assert response.status_code == 200
    body = response.json()
    assert set(body) == ENVELOPE_KEYS
    assert body["code"] == 0
    assert body["message"] == "preview"
    data = body["data"]
    assert data["scan_mode"] == "wechat"
    assert data["task_count"] == 3
    assert data["android_count"] == int(expected_android)
    assert data["iphone_count"] == 3 - int(expected_android)
    assert data["pool"] == {"android": 2, "iphone": 1}
    assert data["random_state_preserved"] is True
    # 与直接调用（同种子）逐台一致：UA 与顺序都相同
    assert [item["user_agent"] for item in data["devices"]] == [
        str(device["userAgent"]) for device in expected_devices
    ]
    # id 与分组落在池内序号上，且与 stats?include=ua 同口径
    for item in data["devices"]:
        assert item["group"] in {"android", "iphone"}
        assert item["id"].startswith(f"dev_wechat_{item['group']}_")
    assert {item["id"] for item in data["devices"]} <= {
        "dev_wechat_android_000",
        "dev_wechat_android_001",
        "dev_wechat_iphone_000",
    }


def test_devices_preview_preserves_random_state(tmp_path: Path) -> None:
    """预演快照/还原 random 全局状态：不消耗真实任务的随机序列（4.6 节）。"""
    settings = prepare_runtime(tmp_path)
    seed = 777
    random.seed(seed)
    with running_client(settings) as client:
        response = client.post(
            "/api/v1/devices/preview",
            json={"scan_mode": "wechat", "task_count": 2, "android_ratio": 1.0},
            headers=admin_headers(settings),
        )
    assert response.status_code == 200

    # 若预演消耗了随机序列，这里的第一个随机数就不会等于种子后的第一个值
    assert random.random() == random.Random(seed).random()
    assert response.json()["data"]["android_count"] == 2


def test_devices_preview_never_starts_browser(tmp_path: Path) -> None:
    """预演不启动浏览器：不 import playwright / 不触达引擎 session 模块。"""
    settings = prepare_runtime(tmp_path)
    before = set(sys.modules)
    with running_client(settings) as client:
        response = client.post(
            "/api/v1/devices/preview",
            json={"scan_mode": "browser", "task_count": 1, "android_ratio": 1.0},
            headers=admin_headers(settings),
        )
    after = set(sys.modules)

    assert response.status_code == 200

    new_modules = after - before
    assert not any("playwright" in name for name in new_modules), new_modules
    assert "libs.kunkun_engine.session" not in new_modules
    source = Path(resources_module.__file__).read_text(encoding="utf-8")
    assert "playwright" not in source
    assert "run_session" not in source


def test_devices_preview_empty_pool_returns_409(tmp_path: Path) -> None:
    """预演时目标模式设备池为空 -> 409 device_pool_empty。"""
    settings = prepare_runtime(tmp_path, device_payload=empty_device_config_payload())
    with running_client(settings) as client:
        response = client.post(
            "/api/v1/devices/preview",
            json={"scan_mode": "soul", "task_count": 2, "android_ratio": 0.5},
            headers=admin_headers(settings),
        )

    assert response.status_code == 409
    body = response.json()
    assert body["err_code"] == "device_pool_empty"
    assert body["data"]["mode"] == "soul"


def test_devices_preview_does_not_write_device_library(tmp_path: Path) -> None:
    """统计与预演都只读设备库：文件字节与 mtime 前后一致。"""
    settings = prepare_runtime(tmp_path)
    library = tmp_path / "DeviceDataDecode.json"
    original_bytes = library_bytes(tmp_path)
    original_mtime = library.stat().st_mtime_ns

    with running_client(settings) as client:
        headers = admin_headers(settings)
        client.get("/api/v1/devices/stats?include_ua=true", headers=headers)
        client.post(
            "/api/v1/devices/preview",
            json={"scan_mode": "wechat", "task_count": 2, "android_ratio": 0.5},
            headers=headers,
        )

    assert library_bytes(tmp_path) == original_bytes
    assert library.stat().st_mtime_ns == original_mtime


# --------------------------------------------------------------------------- #
# 3. POST /api/v1/proxies/test
# --------------------------------------------------------------------------- #


def test_proxies_test_success_shape(tmp_path: Path, monkeypatch) -> None:
    """成功形状 {ok, outbound_ip, latency_ms, error}，且口令被脱敏。"""
    settings = prepare_runtime(tmp_path)
    calls: dict[str, Any] = {}

    def fake_outbound(proxy: Any, **_kwargs: Any) -> tuple[str, str]:
        calls["outbound_proxy"] = proxy
        return "203.0.113.7", "https://ip.example.com/"

    def fake_target(proxy: Any, target_url: str) -> tuple[bool, str]:
        calls["target"] = (proxy, target_url)
        return True, "代理目标连通性正常"

    monkeypatch.setattr(resources_module, "query_outbound_ip", fake_outbound)
    monkeypatch.setattr(resources_module, "proxy_can_connect_target_url", fake_target)

    with running_client(settings) as client:
        response = client.post(
            "/api/v1/proxies/test",
            json={
                "endpoint": "socks5://proxyuser:SUPERSECRET@1.2.3.4:1080",
                "target_url": "https://example.com/landing",
            },
            headers=admin_headers(settings),
        )

    assert response.status_code == 200
    body = response.json()
    assert set(body) == ENVELOPE_KEYS
    assert body["code"] == 0
    data = body["data"]
    assert data["ok"] is True
    assert data["connected"] is True
    assert data["outbound_ip"] == "203.0.113.7"
    assert isinstance(data["latency_ms"], int) and data["latency_ms"] >= 0
    assert data["error"] is None
    assert data["kind"] == "socks5"
    assert data["target_url"] == "https://example.com/landing"
    assert data["checked_at"]
    # endpoint 已脱敏：userinfo 换成 ***，口令不出现在响应里
    assert "SUPERSECRET" not in response.text
    assert "proxyuser" not in response.text
    assert data["endpoint"] == "socks5://***@1.2.3.4:1080"
    # 真正用于探测的端点仍保留口令（否则代理认证会失败）
    assert calls["outbound_proxy"] == "socks5://proxyuser:SUPERSECRET@1.2.3.4:1080"
    assert calls["target"][1] == "https://example.com/landing"


def test_proxies_test_network_failure_returns_structured_error(
    tmp_path: Path, monkeypatch
) -> None:
    """代理连不上目标：409 proxy_unreachable + 结构化 data，不是 500。"""
    settings = prepare_runtime(tmp_path)

    def fake_outbound(_proxy: Any, **_kwargs: Any) -> tuple[None, str]:
        return None, "https://ip.example.com/"

    def fake_target(_proxy: Any, _target_url: str) -> tuple[bool, str]:
        return False, "SOCKS5无法连接目标，响应码=0x05"

    monkeypatch.setattr(resources_module, "query_outbound_ip", fake_outbound)
    monkeypatch.setattr(resources_module, "proxy_can_connect_target_url", fake_target)

    with running_client(settings) as client:
        response = client.post(
            "/api/v1/proxies/test",
            json={"endpoint": "1.2.3.4:1080", "target_url": "https://example.com/"},
            headers=admin_headers(settings),
        )

    assert response.status_code == 409
    body = response.json()
    assert set(body) == ENVELOPE_KEYS
    assert body["code"] == 409
    assert body["err_code"] == "proxy_unreachable"
    assert body["request_id"].startswith("req_")
    assert "Traceback" not in response.text

    data = body["data"]
    assert data["ok"] is False
    assert data["connected"] is False
    assert data["outbound_ip"] is None
    assert data["latency_ms"] >= 0
    assert "SOCKS5" in data["error"]
    assert data["kind"] == "socks5"
    assert data["retriable"] is True


def test_proxies_test_unexpected_exception_is_wrapped(tmp_path: Path, monkeypatch) -> None:
    """底层抛异常也收敛成结构化结果：仍是 409，不是 500。"""
    settings = prepare_runtime(tmp_path)

    def boom(_proxy: Any, **_kwargs: Any) -> tuple[None, str]:
        raise RuntimeError("网络不可用（网络层异常）")

    monkeypatch.setattr(resources_module, "query_outbound_ip", boom)

    with running_client(settings) as client:
        response = client.post(
            "/api/v1/proxies/test",
            json={"endpoint": "1.2.3.4:1080"},
            headers=admin_headers(settings),
        )

    assert response.status_code == 409
    body = response.json()
    assert body["err_code"] == "proxy_unreachable"
    assert body["data"]["ok"] is False
    assert "RuntimeError" in body["data"]["error"]
    assert "Traceback" not in response.text


def test_proxies_test_provider_url(tmp_path: Path, monkeypatch) -> None:
    """代理 API URL：先解析出 ip:port 再测，响应里 Key 全部脱敏。"""
    settings = prepare_runtime(tmp_path)
    resolved_calls: list[str] = []

    def fake_resolve(endpoint: str, *_args: Any, **_kwargs: Any) -> tuple[str, str, None, None]:
        resolved_calls.append(endpoint)
        return "1.2.3.4:1080", "203.0.113.9", None, None

    def fake_target(_proxy: Any, _target_url: str) -> tuple[bool, str]:
        return True, "HTTP代理CONNECT目标正常"

    monkeypatch.setattr(resources_module, "get_proxy_ip", fake_resolve)
    monkeypatch.setattr(resources_module, "proxy_can_connect_target_url", fake_target)

    with running_client(settings) as client:
        response = client.post(
            "/api/v1/proxies/test",
            json={
                "endpoint": "https://proxy.example.com/get?action=get_ip&key=SECRETAPIKEY",
                "target_url": "https://example.com/landing",
            },
            headers=admin_headers(settings),
        )

    assert response.status_code == 200
    body = response.json()
    data = body["data"]
    assert data["ok"] is True
    assert data["kind"] == "provider"
    assert data["outbound_ip"] == "203.0.113.9"
    assert resolved_calls and resolved_calls[0].startswith("https://proxy.example.com/get?")
    assert "SECRETAPIKEY" not in response.text
    assert "key=***" in data["endpoint"]


def test_proxies_test_requires_proxies_test_scope(tmp_path: Path, monkeypatch) -> None:
    """缺 proxies:test -> 403 forbidden_scope；有该 scope -> 200。"""
    settings = prepare_runtime(tmp_path)
    monkeypatch.setattr(
        resources_module,
        "query_outbound_ip",
        lambda _proxy, **_kwargs: ("203.0.113.7", "https://ip.example.com/"),
    )

    with running_client(settings) as client:
        forbidden = client.post(
            "/api/v1/proxies/test",
            json={"endpoint": "1.2.3.4:1080"},
            headers=scoped_headers(settings, ["read"]),
        )
        allowed = client.post(
            "/api/v1/proxies/test",
            json={"endpoint": "1.2.3.4:1080"},
            headers=scoped_headers(settings, ["proxies:test"]),
        )

    assert forbidden.status_code == 403
    body = forbidden.json()
    assert body["err_code"] == "forbidden_scope"
    assert body["data"]["required_scopes"] == ["proxies:test"]
    assert body["data"]["missing_scopes"] == ["proxies:test"]

    assert allowed.status_code == 200
    assert allowed.json()["data"]["ok"] is True


def test_proxies_test_rejects_invalid_endpoint_and_target(tmp_path: Path) -> None:
    """非法 endpoint -> 422 invalid_spec；非法 target_url -> 422 invalid_target_url。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as client:
        headers = admin_headers(settings)
        missing_port = client.post(
            "/api/v1/proxies/test", json={"endpoint": "1.2.3.4"}, headers=headers
        )
        whitespace = client.post(
            "/api/v1/proxies/test", json={"endpoint": "not a proxy"}, headers=headers
        )
        empty = client.post("/api/v1/proxies/test", json={"endpoint": ""}, headers=headers)
        bad_target = client.post(
            "/api/v1/proxies/test",
            json={"endpoint": "1.2.3.4:1080", "target_url": "ftp://example.com/x"},
            headers=headers,
        )
        unknown_field = client.post(
            "/api/v1/proxies/test",
            json={"endpoint": "1.2.3.4:1080", "password": "leak"},
            headers=headers,
        )

    assert missing_port.status_code == 422
    body = missing_port.json()
    assert body["err_code"] == "invalid_spec"
    assert body["data"]["fields"][0]["field"] == "endpoint"

    assert whitespace.status_code == 422
    assert whitespace.json()["err_code"] == "invalid_spec"

    assert empty.status_code == 422
    assert empty.json()["err_code"] == "invalid_spec"

    assert bad_target.status_code == 422
    target_body = bad_target.json()
    assert target_body["err_code"] == "invalid_target_url"
    assert target_body["data"]["fields"][0]["field"] == "target_url"

    # extra=forbid：多传字段直接拒绝，避免口令类字段被静默吞掉
    assert unknown_field.status_code == 422
    assert unknown_field.json()["err_code"] == "invalid_spec"


# --------------------------------------------------------------------------- #
# 4. GET /api/v1/config
# --------------------------------------------------------------------------- #


def test_config_view_is_redacted(tmp_path: Path) -> None:
    """白名单 12 键 + 服务配置；响应全文不含 Key/代理口令/绝对路径。"""
    settings = prepare_runtime(tmp_path)
    ini_before = (tmp_path / "setting.ini").read_text(encoding="utf-8")

    with running_client(settings) as client:
        response = client.get("/api/v1/config", headers=admin_headers(settings))

    assert response.status_code == 200
    body = response.json()
    assert set(body) == ENVELOPE_KEYS
    assert body["code"] == 0
    data = body["data"]

    runtime = data["settings"]
    assert len(resources_module.CONFIG_WHITELIST) == 12
    assert set(runtime) == {
        "scan_mode",
        "task_count",
        "scan_count_min",
        "scan_count_max",
        "android_ratio",
        "net_type_wifi",
        "no_proxy",
        "enable_net_type",
        "no_edit_wechat_version",
        "captcha_enabled",
        "captcha_rate",
        "simulate_click_enabled",
    }
    assert runtime["scan_mode"] == "wechat"
    assert runtime["task_count"] == 3
    assert runtime["scan_count_min"] == 1
    assert runtime["scan_count_max"] == 5
    assert runtime["android_ratio"] == pytest.approx(0.6)
    assert runtime["net_type_wifi"] is True
    assert runtime["no_proxy"] is False
    assert runtime["enable_net_type"] is True
    assert runtime["no_edit_wechat_version"] is True
    assert runtime["captcha_enabled"] is True
    assert runtime["captcha_rate"] == pytest.approx(0.75)
    assert runtime["simulate_click_enabled"] is False

    assert data["settings_available"] is True
    assert data["settings_source"] == "setting.ini"  # 只有文件名，不含目录
    assert data["redacted"] is True
    assert set(data["withheld_keys"]) == SENSITIVE_INI_KEYS
    assert data["warnings"] == []

    service = data["service"]
    assert service["api_version"] == API_VERSION
    assert service["api_prefix"] == "/api/v1"
    assert service["port"] == settings.port
    assert service["max_concurrency"] == settings.max_concurrency
    assert service["queue_size"] == settings.queue_size
    assert service["rate_limit_per_minute"] == settings.rate_limit_per_minute
    assert "data_dir" not in service and "runtime_dir" not in service
    assert "db_path" not in response.text
    assert str(tmp_path) not in response.text

    for snippet in FORBIDDEN_SNIPPETS:
        assert snippet not in response.text, f"响应泄漏敏感串: {snippet}"

    # 只读：请求前后 setting.ini 一字未改
    assert (tmp_path / "setting.ini").read_text(encoding="utf-8") == ini_before


def test_config_view_requires_config_scope(tmp_path: Path) -> None:
    """缺 config:read -> 403；read 蕴含 config:read -> 200。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as client:
        forbidden = client.get(
            "/api/v1/config", headers=scoped_headers(settings, ["devices:read"])
        )
        allowed = client.get("/api/v1/config", headers=scoped_headers(settings, ["read"]))

    assert forbidden.status_code == 403
    body = forbidden.json()
    assert body["err_code"] == "forbidden_scope"
    assert body["data"]["required_scopes"] == ["config:read"]

    assert allowed.status_code == 200
    assert allowed.json()["data"]["settings_available"] is True


def test_config_view_without_setting_file_degrades_safely(tmp_path: Path) -> None:
    """没有 setting.ini 时安全降级：200 + 全 null + 提示，且不泄漏任何路径。"""
    settings = prepare_runtime(tmp_path, ini_text=None)
    with running_client(settings) as client:
        response = client.get("/api/v1/config", headers=admin_headers(settings))

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["settings_available"] is False
    assert data["settings_source"] == "setting.ini"
    assert all(value is None for value in data["settings"].values())
    assert data["withheld_keys"] == []
    assert data["warnings"], "缺少 setting.ini 时应有提示"
    assert str(tmp_path) not in response.text
    assert "/Users/" not in response.text


def test_redact_helper_masks_secrets() -> None:
    """redact()：URL 口令、查询参数、sk- Key、绝对路径与嵌套结构都能脱敏。"""
    raw = (
        "https://user:pw123@proxy.example.com:8080/api?key=abc123&sign=zzz "
        "sk-live-XYZW"
    )
    masked = resources_module.redact(raw)
    assert "pw123" not in masked
    assert "abc123" not in masked
    assert "sign=***" in masked
    assert "sk-***" in masked
    assert "proxy.example.com:8080" in masked

    assert resources_module.redact("/Users/crymang/Work/api_data/kunkun.db") == (
        "<redacted-path>"
    )
    nested = resources_module.redact(
        {"a": ["/home/ubuntu/x.log", "ok"], "b": {"token": "keep-name"}}
    )
    assert nested == {"a": ["<redacted-path>", "ok"], "b": {"token": "keep-name"}}
    assert resources_module.redact(123) == 123


# --------------------------------------------------------------------------- #
# 5. OpenAPI
# --------------------------------------------------------------------------- #


def test_openapi_lists_resource_endpoints(tmp_path: Path) -> None:
    """OpenAPI 3.1 里四个资源端点齐全，都带中文 summary 且归入 resources 分组。"""
    settings = prepare_runtime(tmp_path)
    with running_client(settings) as client:
        schema = client.get("/api/v1/openapi.json").json()

    expected = {
        "/api/v1/devices/stats": "get",
        "/api/v1/devices/preview": "post",
        "/api/v1/proxies/test": "post",
        "/api/v1/config": "get",
    }
    for path, method in expected.items():
        assert path in schema["paths"], f"OpenAPI 缺少 {path}"
        operation = schema["paths"][path][method]
        summary = operation["summary"]
        assert any("一" <= char <= "鿿" for char in summary), summary
        assert "resources" in operation["tags"]
