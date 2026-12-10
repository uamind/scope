from libs import Ruln


class FakeContext:
    def __init__(self):
        self.scripts = []

    def add_init_script(self, script):
        self.scripts.append(script)


def test_anti_debug_bypass_covers_blocked_url_detection_vectors():
    script = Ruln.anti_debug_bypass_js()

    assert "__kun_anti_debug_bypass_installed__" in script
    assert "webdriver" in script
    assert "HeadlessChrome" in script
    assert "__playwright" in script
    assert "__pw_manual" in script
    assert "_phantom" in script
    assert "__nightmare" in script
    assert "contextmenu" in script
    assert "F12" in script
    assert "ctrlKey.*shiftKey" in script
    assert "outerWidth\\s*-\\s*window\\.innerWidth" in script
    assert "outerHeight\\s*-\\s*window\\.innerHeight" in script
    assert "performance\\.now" in script
    assert "rawConsoleTable" in script
    assert "console.table" in script
    assert "You don't have permission to use DEVTOOL" in script
    assert "about:blank" in script
    assert "gongyi\\.qq\\.com" in script
    assert "WeixinJSBridge" in script
    assert "QQJSBridge" in script
    assert "mqq" in script
    assert "navigator.plugins" in script
    assert "navigator.mimeTypes" in script
    assert "rawPermissionQuery" in script
    assert "window.chrome" in script
    assert "chrome_fake" in script
    assert "cleanupAutomationGlobals" in script
    assert "cdc_" in script
    assert "querySelector" in script
    assert "zh-CN" in script


def test_anti_debug_bypass_covers_xentry_in_app_browser_gate():
    script = Ruln.anti_debug_bypass_js()

    assert "WeixinJSBridge" in script
    assert "window.wx" in script
    assert "QQJSBridge" in script
    assert "window.mqq" in script
    assert "window.qbrowser" in script
    assert "isQQRuntime" in script
    assert "isWechatRuntime" in script
    assert "MicroMessenger" in script
    assert "V1_AND_SQ_" in script


def test_anti_debug_bypass_is_silent_for_runtime_console_fingerprint():
    script = Ruln.anti_debug_bypass_js()

    assert "console.debug" not in script
    assert "[KunBypass]" not in script


def test_anti_debug_bypass_keeps_landing_iframe_visible_instead_of_news_fallback():
    script = Ruln.anti_debug_bypass_js()

    assert "keepLandingIframeVisible" in script
    assert "applyGenericLandingFallback" not in script
    assert "knownLandingRules" not in script
    assert "jsvq\\.garden" not in script
    assert "#pf" in script
    assert "#chatFrame" in script
    assert "frm-container" in script
    assert "fakeArticle.style.display = 'none'" in script
    assert "frameBox.style.display = 'none'" not in script
    assert "body.style.overflow = 'auto'" not in script


def test_fingerprint_profile_preserves_wechat_user_agent_without_sanitizing():
    blocked = "Mozilla/5.0 (Linux; Android 10; Redmi Note 8 Pro Build/RP1A.200720.012; wv) AppleWebKit/537.36 Mobile MicroMessenger/8.0.56"

    profile = Ruln.build_fingerprint_profile(
        {"userAgent": blocked, "platform": "Android"}, seed="blocked-ua"
    )

    assert profile["userAgent"] == blocked
    assert "Redmi Note 8 Pro" in profile["userAgent"]
    assert "RP1A.200720" in profile["userAgent"]
    assert "MicroMessenger" in profile["userAgent"]


def test_fingerprint_profile_preserves_complete_qq_user_agent():
    qq_ua = (
        "Mozilla/5.0 (Linux; Android 13; Pixel 7 Build/TQ3A.230805.001; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/130.0.0.0 "
        "Mobile Safari/537.36 MQQBrowser/6.2 TBS/047001 V1_AND_SQ_9.1.30_6830_YYB_D "
        "QQ/9.1.30.15700 NetType/WIFI WebP/0.3.0 Pixel/1080 StatusBarHeight/80 "
        "SimpleUISwitch/0 QQTheme/1000 InMagicWin/0 StudyMode/0 CurrentMode/0 "
        "CurrentFontScale/1.0 GlobalDensityScale/0.9818182 AppId/537258220"
    )

    profile = Ruln.build_fingerprint_profile(
        {"userAgent": qq_ua, "platform": "Android"}, seed="qq-ua"
    )

    assert profile["userAgent"] == qq_ua
    assert "MQQBrowser" in profile["userAgent"]
    assert "TBS/" in profile["userAgent"]
    assert " QQ/" in profile["userAgent"]
    assert "V1_AND_SQ" in profile["userAgent"]
    assert "Chrome/130.0.0.0" in profile["userAgent"]
    assert "Mobile Safari/537.36" in profile["userAgent"]


def test_fingerprint_spoof_uses_profile_user_agent_without_host_specific_rewrite():
    qq_ua = (
        "Mozilla/5.0 (Linux; Android 13; Pixel 7 Build/TQ3A.230805.001; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/130.0.0.0 "
        "Mobile Safari/537.36 MQQBrowser/6.2 TBS/047001 "
        "V1_AND_SQ_9.1.30_6830_YYB_D QQ/9.1.30.15700 NetType/WIFI"
    )

    script = Ruln.fingerprint_spoof_js(
        {"userAgent": qq_ua, "platform": "Android"},
        seed="qq-visible-ua",
    )

    assert "originalUserAgent" not in script
    assert "qqLandingHostRules" not in script
    assert "krsfhvw\\.cn" not in script
    assert "f7d9h\\.garden" not in script
    assert "const visibleUserAgent = fp.userAgent;" in script
    assert "QQ/9.1.30.15700" in script


def test_fingerprint_spoof_profiles_mode_specific_js_runtime_environment():
    qq_ua = (
        "Mozilla/5.0 (Linux; Android 13; Pixel 7 Build/TQ3A.230805.001; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/130.0.0.0 "
        "Mobile Safari/537.36 MQQBrowser/6.2 TBS/047001 "
        "V1_AND_SQ_9.1.30_6830_YYB_D QQ/9.1.30.15700 NetType/WIFI"
    )
    wechat_ua = (
        "Mozilla/5.0 (Linux; Android 13; Pixel 7 Build/TQ3A.230805.001; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/130.0.0.0 "
        "Mobile Safari/537.36 MicroMessenger/8.0.50 NetType/WIFI"
    )

    qq_profile = Ruln.build_fingerprint_profile({"userAgent": qq_ua}, seed="qq-runtime")
    wechat_profile = Ruln.build_fingerprint_profile(
        {"userAgent": wechat_ua}, seed="wechat-runtime"
    )
    browser_profile = Ruln.build_fingerprint_profile(
        {"userAgent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0.0.0"},
        seed="browser-runtime",
    )
    script = Ruln.fingerprint_spoof_js({"userAgent": qq_ua}, seed="qq-runtime")

    assert qq_profile["runtimeMode"] == "qq"
    assert qq_profile["qqRuntime"]["enabled"] is True
    assert qq_profile["qqRuntime"]["qqVersion"] == "9.1.30.15700"
    assert wechat_profile["runtimeMode"] == "wechat"
    assert wechat_profile["wechatRuntime"]["enabled"] is True
    assert wechat_profile["wechatRuntime"]["wechatVersion"] == "8.0.50"
    assert browser_profile["runtimeMode"] == "browser"
    assert browser_profile["qqRuntime"]["enabled"] is False
    assert browser_profile["wechatRuntime"]["enabled"] is False
    assert "exposeQQRuntime" in script
    assert "QQJSBridgeReady" in script
    assert "qbrowser" in script
    assert "QbizApi" in script
    assert "exposeWechatRuntime" in script
    assert "WeixinJSBridgeReady" in script
    assert "__wxjs_environment" in script
    assert "checkJsApi" in script
    assert "miniProgram" in script
    assert "getEnv" in script
    assert "exposeChromeRuntimeShell" in script
    assert "chrome_fake" in script


def test_mobile_fingerprint_spoof_uses_empty_native_like_plugins_and_portrait_orientation():
    ua = "Mozilla/5.0 (Linux; Android 16; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36"
    profile = Ruln.build_fingerprint_profile(
        {"userAgent": ua, "platform": "Linux aarch64", "width": 393, "height": 873},
        seed="mobile-empty-plugins",
    )
    script = Ruln.fingerprint_spoof_js(
        {"userAgent": ua, "platform": "Linux aarch64", "width": 393, "height": 873},
        seed="mobile-empty-plugins",
    )

    assert profile["isMobile"] is True
    assert profile["screen"]["width"] == 393
    assert profile["screen"]["height"] == 873
    assert "const emptyPluginArray = createEmptyArrayLike('PluginArray');" in script
    assert "const emptyMimeTypeArray = createEmptyArrayLike('MimeTypeArray');" in script
    assert "Portable Document Format" not in script
    assert (
        "orientationType = isPortraitOrientation ? 'portrait-primary' : 'landscape-primary'"
        in script
    )
    assert "safeDefine(window, 'orientation', { value: orientationAngle" in script
    assert "function get plugins() { [native code] }" not in script


def test_browserscan_host_keeps_full_fingerprint_spoofing_without_ua_change():
    anti_script = Ruln.anti_debug_bypass_js()
    ua = "Mozilla/5.0 (Linux; Android 16; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36"
    fingerprint_script = Ruln.fingerprint_spoof_js(
        {
            "userAgent": ua,
            "platform": "Linux aarch64",
            "vendor": "Qualcomm",
            "renderer": "Adreno (TM) 730",
        },
        seed="browserscan",
    )

    assert "browserscan\\.net" in anti_script
    assert "browserscan\\.net" not in fingerprint_script
    assert "if (isBrowserScanHost) return;" in anti_script
    assert "BrowserScan 会枚举/比对 console、bridge、自定义标记" in anti_script
    assert "if (isBrowserScanHost)" not in fingerprint_script
    assert "只修 webdriver" not in fingerprint_script
    assert ua in fingerprint_script
    assert "navigator.webdriver === undefined" in anti_script
    assert "spoofWebGLContext(window.WebGLRenderingContext" in fingerprint_script
    assert "UNMASKED_VENDOR_WEBGL" in fingerprint_script
    assert "HTMLCanvasElement.prototype.toDataURL" in fingerprint_script
    assert "Adreno (TM) 730" in fingerprint_script


def test_browserscan_init_spoofs_device_fingerprint_but_never_user_agent():
    ua = "Mozilla/5.0 (Linux; Android 16; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36"
    script = Ruln.browserscan_minimal_init_js()

    assert "webdriver" in script
    assert "RTCPeerConnection" in script
    assert "getUserMedia" in script
    assert "userAgent" not in script

    fingerprint_script = Ruln.fingerprint_spoof_js(
        {"userAgent": ua, "platform": "Linux aarch64"}, seed="no-ua-rewrite"
    )
    assert ua in fingerprint_script
    assert "Intl.NumberFormat.prototype.resolvedOptions" in fingerprint_script
    assert "Intl.Collator.prototype.resolvedOptions" in fingerprint_script
    assert "Chrome/148" not in fingerprint_script
    assert "userAgentData" not in script
    assert "spoofWebGLContext(window.WebGLRenderingContext" in fingerprint_script
    assert "HTMLCanvasElement.prototype.toDataURL" in fingerprint_script
    assert "__kun_" not in script
    assert "WebRTC disabled by privacy profile" not in fingerprint_script
    assert "保留原生 RTCPeerConnection" in fingerprint_script


def test_edit_gpu_keeps_only_media_codec_spoofing_without_legacy_canvas_webgl():
    script = Ruln.editGPU(
        vendor="Qualcomm",
        renderer="Adreno (TM) 730",
        angleRenderer="WebKit WebGL",
        webkit="WebKit",
        webglVersion="WebGL 1.0 (OpenGL ES 2.0 Chromium)",
        glslVersion="WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)",
        maxTextureSize=8192,
        mediaType="if (type === 'video/mp4') { return 'maybe'; };",
        eValue=0,
        height=80,
    )

    assert "HTMLMediaElement.prototype.canPlayType" in script
    assert "video/mp4" in script
    assert "CanvasRenderingContext2D" not in script
    assert "HTMLCanvasElement.prototype.toDataURL" not in script
    assert "WebGLRenderingContext" not in script
    assert "getParameter" not in script
    assert "console.log" not in script
    assert "Math.random" not in script


def test_fingerprint_spoof_webgl_uses_canvasblocker_style_extended_table():
    profile = Ruln.build_fingerprint_profile(
        {
            "userAgent": "Mozilla/5.0 (Linux; Android 16; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36",
            "platform": "Linux aarch64",
            "vendor": "Qualcomm",
            "renderer": "Adreno (TM) 730",
            "height": 2400,
        },
        seed="webgl-table",
    )
    script = Ruln.fingerprint_spoof_js(
        {
            "userAgent": profile["userAgent"],
            "platform": "Linux aarch64",
            "vendor": "Qualcomm",
            "renderer": "Adreno (TM) 730",
            "height": 2400,
        },
        seed="webgl-table",
    )

    for pname in (
        "2928",  # DEPTH_RANGE
        "32883",  # MAX_3D_TEXTURE_SIZE
        "33000",  # MAX_ELEMENTS_VERTICES
        "33001",  # MAX_ELEMENTS_INDICES
        "3379",  # MAX_TEXTURE_SIZE
        "3386",  # MAX_VIEWPORT_DIMS
        "33901",  # ALIASED_POINT_SIZE_RANGE
        "33902",  # ALIASED_LINE_WIDTH_RANGE
        "34024",  # MAX_RENDERBUFFER_SIZE
        "34045",  # MAX_TEXTURE_LOD_BIAS
        "34076",  # MAX_CUBE_MAP_TEXTURE_SIZE
        "34921",  # MAX_VERTEX_ATTRIBS
        "34930",  # MAX_TEXTURE_IMAGE_UNITS
        "35071",  # MAX_ARRAY_TEXTURE_LAYERS
        "35371",  # MAX_VERTEX_UNIFORM_BLOCKS
        "35373",  # MAX_FRAGMENT_UNIFORM_BLOCKS
        "35374",  # MAX_COMBINED_UNIFORM_BLOCKS
        "35375",  # MAX_UNIFORM_BUFFER_BINDINGS
        "35376",  # MAX_UNIFORM_BLOCK_SIZE
        "35377",  # MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS
        "35379",  # MAX_COMBINED_FRAGMENT_UNIFORM_COMPONENTS
        "35657",  # MAX_FRAGMENT_UNIFORM_COMPONENTS
        "35658",  # MAX_VERTEX_UNIFORM_COMPONENTS
        "35659",  # MAX_VARYING_COMPONENTS
        "35660",  # MAX_VERTEX_TEXTURE_IMAGE_UNITS
        "35661",  # MAX_COMBINED_TEXTURE_IMAGE_UNITS
        "35968",  # MAX_TRANSFORM_FEEDBACK_SEPARATE_COMPONENTS
        "35978",  # MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS
        "36203",  # MAX_ELEMENT_INDEX
        "36347",  # MAX_VERTEX_UNIFORM_VECTORS
        "36348",  # MAX_VARYING_VECTORS
        "36349",  # MAX_FRAGMENT_UNIFORM_VECTORS
        "37154",  # MAX_VERTEX_OUTPUT_COMPONENTS
        "37157",  # MAX_FRAGMENT_INPUT_COMPONENTS
    ):
        assert pname in profile["webglParameterTable"]
        assert f'"{pname}":' in script
    assert "fp.webglParameterTable" in script
    assert "fp.webglSupportedExtensions" in script
    assert "WEBGL_compressed_texture_astc" in script
    assert profile["deviceMemory"] in (4, 8)
    assert 6 not in {profile["deviceMemory"]}
    assert "Adreno (TM) 730" in script


def test_fingerprint_spoof_webgl_hooks_debug_extension_and_read_pixels():
    profile = Ruln.build_fingerprint_profile(
        {
            "userAgent": "Mozilla/5.0 (Linux; Android 16; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36",
            "platform": "Linux aarch64",
            "vendor": "Qualcomm",
            "renderer": "Adreno (TM) 730",
        },
        seed="canvasblocker-webgl-readout",
    )
    script = Ruln.fingerprint_spoof_js(
        {
            "userAgent": "Mozilla/5.0 (Linux; Android 16; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36",
            "platform": "Linux aarch64",
            "vendor": "Qualcomm",
            "renderer": "Adreno (TM) 730",
        },
        seed="canvasblocker-webgl-readout",
    )

    assert "WEBGL_debug_renderer_info" in script
    assert "UNMASKED_VENDOR_WEBGL" in script
    assert "UNMASKED_RENDERER_WEBGL" in script
    assert "Proto, 'getExtension'" in script
    assert "Proto, 'getSupportedExtensions'" in script
    assert "Proto, 'getContextAttributes'" in script
    assert "Proto, 'readPixels'" in script
    assert "applyStableWebglPixelNoise" in script
    assert "webglCanvasContexts" in script
    assert "HTMLCanvasElement.prototype.getContext" in script
    assert "ctx.putImageData(imageData, 0, 0)" in script
    assert "fp.webglPixelNoise || noise" in script
    assert "seedInt" in script
    assert "rawReadPixels.apply(this, arguments)" in script
    assert any(profile["canvasNoise"][:3])
    assert any(profile["webglPixelNoise"][:3])


def test_fingerprint_spoof_canvas_hooks_offscreen_readouts():
    script = Ruln.fingerprint_spoof_js(
        {
            "userAgent": "Mozilla/5.0 (Linux; Android 16; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36",
            "platform": "Linux aarch64",
        },
        seed="canvasblocker-offscreen",
    )

    assert "OffscreenCanvas.prototype.convertToBlob" in script
    assert "OffscreenCanvas.prototype.toBlob" in script
    assert "cloneOffscreenWithStableNoise" in script
    assert "CanvasBlocker" in script
    assert "console.debug" not in script


def test_fingerprint_spoof_audio_uses_canvasblocker_style_multi_api_noise():
    script = Ruln.fingerprint_spoof_js(
        {
            "userAgent": "Mozilla/5.0 (Linux; Android 16; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36",
            "platform": "Linux aarch64",
        },
        seed="audio-noise",
    )

    assert "AudioBuffer.prototype.getChannelData" in script
    assert "AudioBuffer.prototype.copyFromChannel" in script
    assert "AnalyserNode" in script
    assert "getFloatFrequencyData" in script
    assert "getByteFrequencyData" in script
    assert "getFloatTimeDomainData" in script
    assert "getByteTimeDomainData" in script
    assert "BiquadFilterNode" in script
    assert "IIRFilterNode" in script
    assert "getFrequencyResponse" in script
    assert "audioFakedArrays" in script
    assert "audioFloatCache" in script
    assert "fp.audioFixedIndex" in script
    assert "Math.random" not in script
    assert "Audio 指纹不做运行时加噪" not in script


def test_fingerprint_spoof_covers_canvasblocker_remaining_readout_apis():
    script = Ruln.fingerprint_spoof_js(
        {
            "userAgent": "Mozilla/5.0 (Linux; Android 16; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36",
            "platform": "Linux aarch64",
            "width": 393,
            "height": 873,
        },
        seed="canvasblocker-full-readouts",
    )

    assert "canvasBlockerChangedFunctions" in script
    assert "canvasBlockerChangedGetters" in script

    for marker in (
        "CanvasRenderingContext2D.prototype.isPointInPath",
        "CanvasRenderingContext2D.prototype.isPointInStroke",
        "CanvasRenderingContext2D.prototype.fillText",
        "CanvasRenderingContext2D.prototype.strokeText",
        "HTMLCanvasElement.prototype.mozGetAsFile",
        "StorageManager.prototype.estimate",
        "History.prototype, 'length'",
        "Window.prototype, 'name'",
        "Window.prototype, 'opener'",
        "TextMetrics.prototype, 'actualBoundingBoxAscent'",
        "TextMetrics.prototype, 'ideographicBaseline'",
        "Element.prototype, 'getBoundingClientRect'",
        "Range.prototype, 'getClientRects'",
        "SVGGraphicsElement.prototype, 'getBBox'",
        "SVGGeometryElement.prototype, 'getTotalLength'",
        "SVGTextContentElement.prototype, 'getComputedTextLength'",
        "SVGTextContentElement.prototype, 'getSubStringLength'",
        "SVGTextContentElement.prototype, 'getStartPositionOfChar'",
        "SVGTextContentElement.prototype, 'getEndPositionOfChar'",
        "SVGTextContentElement.prototype, 'getExtentOfChar'",
        "SVGGeometryElement.prototype, 'getPointAtLength'",
        "IntersectionObserverEntry.prototype, 'intersectionRect'",
        "IntersectionObserverEntry.prototype, 'boundingClientRect'",
        "IntersectionObserverEntry.prototype, 'rootBounds'",
        "visualViewport",
    ):
        assert marker in script

    for navigator_property in (
        "appCodeName",
        "appName",
        "buildID",
        "oscpu",
        "product",
        "vendorSub",
    ):
        assert navigator_property in script

    assert "stableGeometryNoise" in script
    assert "fakeDOMRectReadout" in script
    assert "registeredRectValues" in script
    assert "findDescriptor" in script
    assert "Object.getPrototypeOf(current)" in script
    assert "if (mapped && propName in mapped) return mapped[propName];" in script
    assert "Math.abs(value % 1) < 0.000001" not in script
    assert "delete navProps.buildID" in script
    assert "delete navProps.oscpu" in script
    assert "'mozConnection', 'mozGetUserMedia'" in script
    assert "const connectionKeys = shouldExposeChromium ? ['connection']" in script


def test_fingerprint_spoof_deletes_navigator_own_descriptors_before_runtime_getters():
    """Firefox/宿主 own descriptor 不能遮蔽微信移动端指纹值。"""
    device = {
        "userAgent": "Mozilla/5.0 (Linux; Android 13; Pixel 7 Build/TQ3A.230805.001; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/130.0.0.0 Mobile Safari/537.36 MicroMessenger/8.0.50 NetType/WIFI Language/zh_CN",
        "platform": "Linux aarch64",
        "width": 390,
        "height": 844,
        "pixelRatio": 3,
        "maxTouchPoints": 5,
    }
    script = Ruln.fingerprint_spoof_js(device, seed="wechat-mobile-descriptors")
    profile = Ruln.build_fingerprint_profile(device, seed="wechat-mobile-descriptors")
    firefox_prefs = Ruln.firefox_fingerprint_prefs(device, profile)

    assert "safeDelete(navigator, key);" in script
    assert "maxTouchPoints" in script
    assert "Linux aarch64" in script
    assert firefox_prefs["general.maxTouchPoints.override"] == 5
    assert firefox_prefs["general.platform.override"] == profile["platform"]
    assert firefox_prefs["general.platform.override"].startswith("Linux ")


def test_wechat_rule_injects_anti_debug_bypass_first():
    import asyncio

    context = FakeContext()
    device = {
        "userAgent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148",
        "platform": "iPhone",
        "vendor": "Apple Computer, Inc.",
        "renderer": "Apple GPU",
        "width": 390,
        "height": 844,
        "pixelRatio": 3,
        "isMobile": True,
        "hasTouch": True,
        "version": "17.0",
    }

    asyncio.run(
        Ruln.wechatRulnAsync(context, device, ".", fingerprint_seed="test-seed")
    )

    assert context.scripts
    assert "__kun_anti_debug_bypass_installed__" in context.scripts[0]


def _wechat_strip_script(device):
    import asyncio

    context = FakeContext()
    asyncio.run(
        Ruln.wechatRulnAsync(context, device, ".", fingerprint_seed="test-seed")
    )
    return next(script for script in context.scripts if "oscpu" in script)


def test_should_strip_user_agent_data_follows_ua_family():
    """缺陷 A（计划书 §4.5）：只有 Safari/iOS 家族删 userAgentData。"""
    android_chrome = (
        "Mozilla/5.0 (Linux; Android 13; HarmonyOS; V2148A; HMSCore 6.15.4.341) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.7204.180 "
        "HuaweiBrowser/16.0.5.311 Mobile Safari/537.36"
    )
    iphone = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 Mobile/15E148"
    )
    ios_chrome = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/120.0.6099.119 "
        "Mobile/15E148 Safari/604.1"
    )
    desktop_safari = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.0 Safari/605.1.15"
    )
    firefox = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:130.0) "
        "Gecko/20100101 Firefox/130.0"
    )

    assert Ruln.should_strip_user_agent_data({"userAgent": android_chrome}) is False
    assert Ruln.should_strip_user_agent_data({"userAgent": iphone}) is True
    assert Ruln.should_strip_user_agent_data({"userAgent": ios_chrome}) is True
    assert Ruln.should_strip_user_agent_data({"userAgent": desktop_safari}) is True
    assert Ruln.should_strip_user_agent_data({"userAgent": firefox}) is False
    assert Ruln.should_strip_user_agent_data({}) is False


def test_wechat_rule_keeps_user_agent_data_for_chromium_family():
    """Chrome 家族：注入脚本里不能删 navigator.userAgentData（否则头有 JS 没有）。"""
    device = {
        "userAgent": (
            "Mozilla/5.0 (Linux; Android 13; HarmonyOS; V2148A; "
            "HMSCore 6.15.4.341) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/138.0.7204.180 HuaweiBrowser/16.0.5.311 Mobile Safari/537.36"
        ),
        "platform": "Linux aarch64",
        "vendor": "Google Inc.",
        "renderer": "Adreno (TM) 730",
        "width": 393,
        "height": 873,
        "pixelRatio": 2.75,
    }

    script = _wechat_strip_script(device)

    assert "delete Object.getPrototypeOf(navigator).userAgentData" not in script
    assert "@KUN_USER_AGENT_DATA_STRIP@" not in script


def test_wechat_rule_strips_user_agent_data_for_safari_family():
    """Safari/iOS 家族：真实 Safari 没有 UA-CH，必须继续删。"""
    device = {
        "userAgent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
            "AppleWebKit/605.1.15 Mobile/15E148"
        ),
        "platform": "iPhone",
        "vendor": "Apple Computer, Inc.",
        "renderer": "Apple GPU",
        "width": 390,
        "height": 844,
        "pixelRatio": 3,
    }

    script = _wechat_strip_script(device)

    assert "delete Object.getPrototypeOf(navigator).userAgentData" in script
    assert "@KUN_USER_AGENT_DATA_STRIP@" not in script
