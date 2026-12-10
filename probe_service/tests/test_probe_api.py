"""探针服务 API 全流程单元测试。"""

import json
import pytest
from pathlib import Path
from fastapi.testclient import TestClient

from probe_service.config import DATA_DIR
from probe_service.main import app
from probe_service.storage import init_db


@pytest.fixture(autouse=True)
def setup_test_db(tmp_path, monkeypatch):
    """每个测试使用独立的临时 SQLite 数据库，避免污染真实环境。"""
    test_db = tmp_path / "test_probe.db"
    monkeypatch.setattr("probe_service.storage.DB_PATH", test_db)
    init_db(test_db)


@pytest.fixture
def client():
    return TestClient(app)


def make_dummy_payload(
    ua: str,
    vendor: str = "Apple Inc.",
    renderer: str = "Apple GPU",
    is_soul: bool = False,
    is_wechat: bool = False,
) -> dict:
    return {
        "sessionId": "test-session-12345",
        "clientTimestamp": 1729432000000,
        "durationMs": 42.5,
        "navigator": {
            "userAgent": ua,
            "platform": "iPhone" if "iPhone" in ua else "Linux aarch64",
            "vendor": "Apple Computer, Inc." if "iPhone" in ua else "Google Inc.",
            "language": "zh-CN",
            "languages": ["zh-CN", "zh"],
            "hardwareConcurrency": 6,
            "maxTouchPoints": 5,
        },
        "userAgentData": {"supported": False},
        "screen": {
            "width": 390,
            "height": 844,
            "availWidth": 390,
            "availHeight": 844,
            "colorDepth": 24,
            "pixelDepth": 24,
        },
        "windowProps": {
            "innerWidth": 390,
            "innerHeight": 750,
            "devicePixelRatio": 3.0,
        },
        "webgl": {
            "supported": True,
            "unmaskedVendor": vendor,
            "unmaskedRenderer": renderer,
            "vendor": vendor,
            "renderer": renderer,
            "maxTextureSize": 16384,
            "extensionsCount": 38,
        },
        "webgl2": {"supported": False},
        "canvas2d": {
            "supported": True,
            "hash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        },
        "audio": {
            "supported": True,
            "audioHash": "c2b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b866",
            "audioSum": 12.3456,
        },
        "hostApp": {
            "bridges": {
                "soulAppDetected": is_soul,
                "wechatDetected": is_wechat,
                "qqDetected": False,
                "douyinDetected": False,
            },
            "soulDetails": {
                "hasSoulApp": is_soul,
                "hasSoulDevice": is_soul,
                "hasOuterUA": is_soul,
            },
        },
        "battery": {"supported": False},
        "connection": {"supported": True, "effectiveType": "4g"},
        "touch": {"hasTouch": True, "maxTouchPoints": 5},
        "sensors": {"hasDeviceOrientation": True},
        "automation": {"webdriver": False},
        "fonts": ["PingFang SC", "Helvetica Neue", "Arial"],
        "mediaDevices": {"supported": True, "total": 3},
        "intl": {
            "timezone": "Asia/Shanghai",
            "timezoneOffset": -480,
            "locale": "zh-CN",
        },
        "storage": {
            "localStorage": "writable",
            "sessionStorage": "writable",
            "indexedDB": True,
        },
        "webrtc": {
            "supported": True,
            "candidateCount": 2,
            "candidates": ["candidate:1 1 UDP 2122260223 192.168.1.100 54321 typ host"],
        },
        "antiTamper": {
            "isTampered": False,
            "toStringIntegrity": True,
            "webdriverOwnProp": False,
        },
        "blinkQuirks": {
            "hasChrome": "iPhone" not in ua,
            "isIframe": False,
        },
        "dingxiang": {
            "hasDingXiangScript": is_soul,
            "dxToken": "dx-test-token-abcdef123456" if is_soul else None,
        },
    }


def test_health_check(client):
    res = client.get("/api/probe/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


def test_html_pages(client):
    res_index = client.get("/")
    assert res_index.status_code == 200
    assert "KunKun 探针服务" in res_index.text

    res_dash = client.get("/dashboard")
    assert res_dash.status_code == 200
    assert "KunKun 指纹样本控制台" in res_dash.text


def test_probe_lifecycle(client):
    # 1. 上报 Soul 样本
    soul_ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 SoulApp/6.38.0 SoulBegin-iOS-6.38.0-WIFI-SoulEnd"
    payload_soul = make_dummy_payload(soul_ua, is_soul=True)
    res_soul = client.post("/api/probe/collect", json=payload_soul)
    assert res_soul.status_code == 200
    data_soul = res_soul.json()
    assert data_soul["success"] is True
    assert data_soul["appDetected"] == "Soul"
    assert data_soul["osName"] == "iOS"
    soul_id = data_soul["sampleId"]

    # 2. 上报微信样本
    wx_ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.50"
    payload_wx = make_dummy_payload(wx_ua, is_wechat=True)
    res_wx = client.post("/api/probe/collect", json=payload_wx)
    assert res_wx.status_code == 200
    assert res_wx.json()["appDetected"] == "WeChat"
    wx_id = res_wx.json()["sampleId"]

    # 3. 上报普通 Safari 样本
    safari_ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
    payload_safari = make_dummy_payload(safari_ua)
    res_safari = client.post("/api/probe/collect", json=payload_safari)
    assert res_safari.status_code == 200
    assert res_safari.json()["appDetected"] == "Standard Browser"

    # 4. 查询样本列表
    res_list = client.get("/api/probe/samples?limit=10")
    assert res_list.status_code == 200
    list_json = res_list.json()
    assert list_json["total"] == 3
    assert len(list_json["samples"]) == 3

    # 5. 条件过滤查询
    res_soul_filtered = client.get("/api/probe/samples?app_filter=Soul")
    assert res_soul_filtered.status_code == 200
    assert res_soul_filtered.json()["total"] == 1
    assert res_soul_filtered.json()["samples"][0]["app_detected"] == "Soul"

    # 6. 单个样本详情读取
    res_detail = client.get(f"/api/probe/samples/{soul_id}")
    assert res_detail.status_code == 200
    detail_data = res_detail.json()
    assert detail_data["sessionId"] == "test-session-12345"
    assert detail_data["serverMeta"]["receivedAt"] is not None

    # 7. 统计数据概览
    res_stats = client.get("/api/probe/stats")
    assert res_stats.status_code == 200
    stats = res_stats.json()
    assert stats["totalSamples"] == 3
    assert stats["appBreakdown"]["Soul"] == 1
    assert stats["appBreakdown"]["WeChat"] == 1
    assert stats["osBreakdown"]["iOS"] == 3

    # 8. KunKun 仿真指纹对比
    res_compare = client.post(
        "/api/probe/compare",
        json={"sampleId": soul_id, "kunkunMode": "soul"},
    )
    assert res_compare.status_code == 200
    comp_json = res_compare.json()
    assert comp_json["sampleId"] == soul_id
    assert "fidelityScore" in comp_json
    assert comp_json["fidelityScore"] >= 0
    assert comp_json["matchedCount"] > 0

    # 9. 导出为 KunKun 格式 (不落盘)
    res_export = client.post(
        "/api/probe/export",
        json={"sampleIds": [soul_id, wx_id], "targetMode": "auto", "appendToKunKun": False},
    )
    assert res_export.status_code == 200
    exp_json = res_export.json()
    assert exp_json["totalExported"] == 2
    assert "soul" in exp_json["modesExported"] or "wechat" in exp_json["modesExported"]

    # 10. 删除样本
    res_del = client.delete(f"/api/probe/samples/{soul_id}")
    assert res_del.status_code == 200
    assert res_del.json()["success"] is True

    # 再次查询已删除的样本应返回 404
    res_del_check = client.get(f"/api/probe/samples/{soul_id}")
    assert res_del_check.status_code == 404


def test_android_device_probe(client):
    """测试 Android 宿主环境与 GPU 特征的解析与入库。"""
    android_ua = "Mozilla/5.0 (Linux; Android 14; 23116PN5BC Build/UKQ1.230804.001; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/128.0.6613.14 Mobile Safari/537.36 aweme/31.0.0"
    payload_android = make_dummy_payload(
        android_ua,
        vendor="Qualcomm",
        renderer="Adreno (TM) 750",
    )
    payload_android["hostApp"]["bridges"]["douyinDetected"] = True
    payload_android["screen"] = {"width": 393, "height": 873}
    payload_android["windowProps"]["devicePixelRatio"] = 3.0

    res = client.post("/api/probe/collect", json=payload_android)
    assert res.status_code == 200
    data = res.json()
    assert data["appDetected"] == "Douyin"
    assert data["osName"] == "Android"


def test_error_handling(client):
    """测试不存在样本的 404 容错机制。"""
    res_detail = client.get("/api/probe/samples/999999")
    assert res_detail.status_code == 404

    res_del = client.delete("/api/probe/samples/999999")
    assert res_del.status_code == 404

    res_comp = client.post("/api/probe/compare", json={"sampleId": 999999, "kunkunMode": "soul"})
    assert res_comp.status_code == 404


def test_export_append_to_file(client, tmp_path, monkeypatch):
    """测试导出直接追加到目标 JSON 文件的全流程。"""
    # 模拟临时设备文件
    test_json_file = tmp_path / "DeviceDataDecode_test.json"
    initial_content = {
        "modes": {
            "soul": {
                "android": [],
                "iphone": [{"userAgent": "existing-sample-ua"}],
            }
        }
    }
    test_json_file.write_text(json.dumps(initial_content), encoding="utf-8")
    monkeypatch.setattr("probe_service.exporter.KUNKUN_DECODE_FILE", test_json_file)

    # 上报一个真机 Soul 样本
    soul_ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 SoulApp/6.38.0 SoulBegin-iOS-6.38.0-WIFI-SoulEnd"
    payload = make_dummy_payload(soul_ua, is_soul=True)
    res = client.post("/api/probe/collect", json=payload)
    sid = res.json()["sampleId"]

    # 导出并追加
    res_exp = client.post(
        "/api/probe/export",
        json={"sampleIds": [sid], "targetMode": "auto", "appendToKunKun": True},
    )
    assert res_exp.status_code == 200
    data = res_exp.json()
    assert data["success"] is True
    assert data["appendedToFile"] is True

    # 验证文件已被追加
    saved_json = json.loads(test_json_file.read_text(encoding="utf-8"))
    iphones = saved_json["modes"]["soul"]["iphone"]
    assert len(iphones) == 2
    assert iphones[1]["userAgent"] == soul_ua
    assert iphones[1]["system"] == "iOS"
    assert iphones[1]["browser"] == "SoulApp"


def test_dingxiang_and_anti_tamper_detection(client):
    """测试顶象专有 Token 捕获与原生函数防篡改/Hook 检测。"""
    soul_ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 SoulApp/6.38.0 SoulBegin-iOS-6.38.0-WIFI-SoulEnd"
    payload = make_dummy_payload(soul_ua, is_soul=True)
    payload["dingxiang"] = {
        "hasDingXiangScript": True,
        "dxToken": "dx-real-token-99887766",
        "hasDxGlobal": True,
    }
    payload["antiTamper"] = {
        "isTampered": True,
        "toStringIntegrity": False,
        "webdriverOwnProp": True,
    }
    payload["intl"] = {
        "timezone": "America/New_York",  # 故意构造时区不一致 (国内真实 IP vs 美国时区)
        "timezoneOffset": 300,
    }

    res = client.post("/api/probe/collect", json=payload)
    assert res.status_code == 200
    sid = res.json()["sampleId"]

    # 调用仿真比对，检测防篡改与时区诊断
    res_comp = client.post("/api/probe/compare", json={"sampleId": sid, "kunkunMode": "soul"})
    assert res_comp.status_code == 200
    comp_data = res_comp.json()

    assert comp_data["dxToken"] == "dx-real-token-99887766"
    assert comp_data["hasDingXiangScript"] is True
    # 因为存在防篡改与时区严重不匹配，关键差异项 criticalDiffs 必须 > 0，逼真度最高受限
    assert comp_data["criticalDiffs"] >= 1
    assert comp_data["fidelityScore"] <= 75

    # 验证建议中包含防篡改告警与时区告警
    suggestions_text = " ".join(comp_data["suggestions"])
    assert "防篡改" in suggestions_text or "Hook" in suggestions_text
    assert "时区" in suggestions_text


