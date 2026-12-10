from libs import Ruln


WECHAT_DEVICE = {
    "userAgent": "Mozilla/5.0 (Linux; Android 11; FIO-BD00 Build/PTACFIO-BD00; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/146.0.7680.177 Mobile Safari/537.36 XWEB/1460075 MMWEBSDK/20260202 MMWEBID/650 REV/de1cccd0f4c5508db482ba76afa31a78c3186e17 MicroMessenger/8.0.71.3080(0x2800473E) WeChat/arm64 Weixin NetType/WIFI Language/zh_CN ABI/arm64",
    "width": 390,
    "height": 844,
    "pixelRatio": 3,
    "platform": "Linux armv8l",
    "renderer": "Adreno (TM) 650",
    "vendor": "Qualcomm",
}


def test_wechat_fingerprint_profile_includes_connection_type():
    profile = Ruln.build_fingerprint_profile(WECHAT_DEVICE, "cijoxsigkk")

    assert profile["wechatRuntime"]["enabled"] is True
    assert profile["connection"]["type"] == "cellular"
    assert profile["connection"]["effectiveType"] in {"4g", "5g"}
    assert profile["maxTouchPoints"] > 0


def test_wechat_focus_runtime_js_exposes_required_mobile_apis():
    script = Ruln.fingerprint_spoof_js(WECHAT_DEVICE, seed="cijoxsigkk")

    assert "type: fp.connection.type || 'cellular'" in script
    assert "defineNavigatorFunction('getBattery'" in script
    assert "defineNavigatorFunction('vibrate'" in script
    assert "defineNavigatorFunction('share'" in script
    assert "document, 'hidden'" in script
    assert "document, 'visibilityState'" in script
    assert "document, 'hasFocus'" in script
    assert "safeDelete(Navigator.prototype, 'getBattery');" in script
    assert "if (!(fp.wechatRuntime && fp.wechatRuntime.enabled))" in script
