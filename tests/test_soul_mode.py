from __future__ import annotations

import re
from pathlib import Path

from libs import device_config, device_manager
from libs.Ruln import build_fingerprint_profile, fingerprint_spoof_js


SAMPLE_ANDROID_SOUL_UA = (
    "Mozilla/5.0 (Linux; Android 16; 23113RKC6C Build/BP2A.250605.031.A3; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/121.0.6167.71 "
    "MQQBrowser/6.2 TBS/048919 Mobile Safari/537.36 "
    "SoulApp/6.38.0/MjMxMTNSS0M34EpvHP7VhQ__9aae1d8f168cefb1df13598e87e826a9/09232006/arm64-v8a/a"
)

SAMPLE_IOS_SOUL_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 SoulBegin-iOS-6.38.0-WIFI-SoulEnd"
)

SAMPLE_WECHAT_UA = (
    "Mozilla/5.0 (Linux; Android 14; 23113RKC6C Build/UKQ1.230804.001; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/122.0.6261.119 "
    "Mobile Safari/537.36 XWEB/1220043 MMWEBSDK/20240301 MMWEBID/1234 "
    "MicroMessenger/8.0.48.2580(0x28003036) Process/toolsmp NetType/WIFI Language/zh_CN ABI/arm64"
)

SAMPLE_QQ_UA = (
    "Mozilla/5.0 (Linux; Android 14; PHS110 Build/UKQ1.230924.001; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/121.0.6167.71 "
    "MQQBrowser/6.2 TBS/047501 Mobile Safari/537.36 V1_AND_SQ_9.2.27_12160_YYB_D QQ/9.2.27.31300 NetType/WIFI"
)


def test_is_soul_user_agent():
    assert device_config.is_soul_user_agent(SAMPLE_ANDROID_SOUL_UA) is True
    assert device_config.is_soul_user_agent(SAMPLE_IOS_SOUL_UA) is True
    assert device_config.is_soul_user_agent(SAMPLE_WECHAT_UA) is False
    assert device_config.is_soul_user_agent(SAMPLE_QQ_UA) is False
    assert device_config.is_soul_user_agent("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15") is False


def test_is_browser_user_agent_excludes_soul():
    assert device_config.is_browser_user_agent(SAMPLE_ANDROID_SOUL_UA) is False
    assert device_config.is_browser_user_agent(SAMPLE_IOS_SOUL_UA) is False
    assert device_config.is_browser_user_agent("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15") is True


def test_normalize_device_record_soul():
    android_rec = device_config.normalize_device_record({"userAgent": SAMPLE_ANDROID_SOUL_UA}, mode="soul")
    assert android_rec["platform"] == "Linux aarch64"
    assert android_rec["vendor"] == "Qualcomm"
    assert android_rec["renderer"] == "Adreno (TM) 740"
    assert android_rec["width"] == 393
    assert android_rec["height"] == 873

    ios_rec = device_config.normalize_device_record({"userAgent": SAMPLE_IOS_SOUL_UA}, mode="soul")
    assert ios_rec["platform"] == "iPhone"
    assert ios_rec["vendor"] == "Apple Inc."
    assert ios_rec["renderer"] == "Apple GPU"
    assert ios_rec["width"] == 390
    assert ios_rec["height"] == 844


def test_replace_net_type_soul_ios():
    device = {"userAgent": SAMPLE_IOS_SOUL_UA}
    # 切换为移动数据 (4G/5G)
    mobile_dev = device_config._replace_net_type(device, net_type_wifi=False)
    assert "-5G-SoulEnd" in mobile_dev["userAgent"] or "-4G-SoulEnd" in mobile_dev["userAgent"]
    assert "-WIFI-SoulEnd" not in mobile_dev["userAgent"]

    # 切换为 WiFi
    wifi_dev = device_config._replace_net_type(mobile_dev, net_type_wifi=True)
    assert "-WIFI-SoulEnd" in wifi_dev["userAgent"]


def test_extract_and_replace_mode_version_soul():
    android_ver = device_manager.extract_mode_version(SAMPLE_ANDROID_SOUL_UA, "soul")
    assert android_ver == "6.38.0"

    ios_ver = device_manager.extract_mode_version(SAMPLE_IOS_SOUL_UA, "soul")
    assert ios_ver == "6.38.0"

    replaced_android = device_manager.replace_mode_version(SAMPLE_ANDROID_SOUL_UA, "soul", "6.40.0")
    assert "SoulApp/6.40.0/" in replaced_android

    replaced_ios = device_manager.replace_mode_version(SAMPLE_IOS_SOUL_UA, "soul", "6.40.0")
    assert "SoulBegin-iOS-6.40.0-" in replaced_ios


def test_load_device_pool_soul():
    config_path = Path(__file__).resolve().parents[1] / "DeviceDataDecode.json"
    pool = device_config.load_device_pool("soul", config_path)
    assert len(pool["android"]) >= 300
    assert len(pool["iphone"]) >= 150

    sample_android = pool["android"][0]
    assert "SoulApp/" in sample_android["userAgent"]
    sample_iphone = pool["iphone"][0]
    assert "SoulBegin-iOS" in sample_iphone["userAgent"]


def test_select_devices_for_mode_soul():
    config_path = Path(__file__).resolve().parents[1] / "DeviceDataDecode.json"
    devices, android_num = device_config.select_devices_for_mode(
        "soul",
        task_count=10,
        android_count=0.7,
        config_file=config_path,
        net_type_wifi=True,
    )
    assert len(devices) == 10
    assert android_num == 7
    for d in devices:
        assert device_config.is_soul_user_agent(d["userAgent"])


def test_build_fingerprint_profile_soul():
    device = {"userAgent": SAMPLE_ANDROID_SOUL_UA}
    fp = build_fingerprint_profile(device)
    assert fp["runtimeMode"] == "soul"
    assert fp["soulRuntime"]["enabled"] is True
    assert fp["soulRuntime"]["soulVersion"] == "6.38.0"
    assert fp["soulRuntime"]["isIos"] is False
    assert fp["wechatRuntime"]["enabled"] is False
    assert fp["qqRuntime"]["enabled"] is False

    js_code = fingerprint_spoof_js(device)
    assert "exposeSoulRuntime" in js_code
    assert "__OUTER_UA__" in js_code
    assert "__ENTRY_FAN_DEVICE__" in js_code
    assert "requestOuterUA" in js_code
    assert "requestTraceContext" in js_code
    assert "AEJSBridgeSync" in js_code
    assert "ANDROID_OBJECT_NAME" in js_code
    assert "AEJSBridge" in js_code
    assert "SoulEventCenter" in js_code
    assert "AEJSBridgeReady" in js_code
    assert "BrowserTiming" in js_code


def test_kunscan_set_scan_mode_soul():
    from libs.KunScan import Ui_Widget

    class Dummy:
        setScanMode = Ui_Widget.setScanMode

    app = Dummy()
    app.setScanMode("soul")
    assert app.scanMode == "soul"
    assert app.bs is False
