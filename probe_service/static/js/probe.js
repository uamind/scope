/**
 * KunKun 设备指纹与浏览器环境全量探针脚本 (Probe Client)
 * 覆盖 9 大探测层级，面向真实设备与主流 App 内嵌 Webview (微信/QQ/Soul/抖音等)
 */
(function (global) {
    'use strict';

    // 脚本解析时刻的宿主注入快照：区分“页面脚本执行前注入”（addJavascriptInterface）
    // 与“onPageFinished 后注入”（evaluateJavascript）两类对象
    const EARLY_HOST_SNAPSHOT = (() => {
        const names = ['AEJSBridgeSync', 'ANDROID_OBJECT_NAME', 'AEJSBridge', 'SoulEventCenter', 'WeixinJSBridge', 'mqq'];
        const snap = { readyState: document.readyState, t: Math.round(performance.now()) };
        names.forEach((n) => { try { snap[n] = typeof window[n]; } catch (e) { snap[n] = '<throws>'; } });
        return snap;
    })();
    let bridgeReadyEventAt = null;
    try {
        document.addEventListener('AEJSBridgeReady', () => { bridgeReadyEventAt = Math.round(performance.now()); });
    } catch (e) { }

    // 辅助工具：计算 SHA-256 哈希
    async function sha256(str) {
        if (!str) return '';
        try {
            const encoder = new TextEncoder();
            const data = encoder.encode(str);
            const hashBuffer = await crypto.subtle.digest('SHA-256', data);
            const hashArray = Array.from(new Uint8Array(hashBuffer));
            return hashArray.map(b => b.toString(16).padStart(2, '0')).join('');
        } catch (e) {
            // 简单降级哈希算法
            let hash = 0;
            for (let i = 0; i < str.length; i++) {
                hash = ((hash << 5) - hash) + str.charCodeAt(i);
                hash |= 0;
            }
            return 'fallback-' + (hash >>> 0).toString(16);
        }
    }

    // 生成前端会话 ID
    function generateSessionId() {
        if (crypto && crypto.randomUUID) {
            return crypto.randomUUID();
        }
        return 'sess-' + Math.random().toString(36).substring(2, 10) + '-' + Date.now();
    }

    // 1. 核心导航属性采集
    function collectNavigator() {
        const nav = window.navigator || {};
        const plugins = [];
        try {
            if (nav.plugins) {
                for (let i = 0; i < nav.plugins.length; i++) {
                    plugins.push(nav.plugins[i].name);
                }
            }
        } catch (e) { }

        const mimeTypes = [];
        try {
            if (nav.mimeTypes) {
                for (let i = 0; i < nav.mimeTypes.length; i++) {
                    mimeTypes.push(nav.mimeTypes[i].type);
                }
            }
        } catch (e) { }

        return {
            userAgent: nav.userAgent || '',
            appVersion: nav.appVersion || '',
            platform: nav.platform || '',
            vendor: nav.vendor || '',
            vendorSub: nav.vendorSub || '',
            product: nav.product || '',
            productSub: nav.productSub || '',
            language: nav.language || '',
            languages: Array.isArray(nav.languages) ? Array.from(nav.languages) : [nav.language || ''],
            hardwareConcurrency: nav.hardwareConcurrency || 0,
            deviceMemory: nav.deviceMemory || null,
            maxTouchPoints: nav.maxTouchPoints || 0,
            cookieEnabled: !!nav.cookieEnabled,
            onLine: !!nav.onLine,
            pdfViewerEnabled: !!nav.pdfViewerEnabled,
            doNotTrack: nav.doNotTrack || null,
            webdriver: !!nav.webdriver,
            plugins: plugins,
            pluginCount: plugins.length,
            mimeTypeCount: mimeTypes.length,
        };
    }

    // 2. Client Hints 高熵数据采集
    async function collectUserAgentData() {
        const nav = window.navigator || {};
        const uad = nav.userAgentData;
        if (!uad) {
            return { supported: false };
        }

        const base = {
            supported: true,
            mobile: uad.mobile,
            platform: uad.platform,
            brands: uad.brands ? Array.from(uad.brands) : [],
        };

        if (typeof uad.getHighEntropyValues === 'function') {
            try {
                const high = await uad.getHighEntropyValues([
                    'architecture',
                    'bitness',
                    'model',
                    'platformVersion',
                    'fullVersionList',
                    'wow64'
                ]);
                return { ...base, highEntropy: high };
            } catch (e) {
                base.highEntropyError = e.message;
            }
        }
        return base;
    }

    // 3. 屏幕与视口属性
    function collectScreenAndWindow() {
        const scr = window.screen || {};
        const orientation = scr.orientation || {};

        const screenData = {
            width: scr.width || 0,
            height: scr.height || 0,
            availWidth: scr.availWidth || 0,
            availHeight: scr.availHeight || 0,
            colorDepth: scr.colorDepth || 0,
            pixelDepth: scr.pixelDepth || 0,
            orientationType: orientation.type || null,
            orientationAngle: typeof orientation.angle === 'number' ? orientation.angle : null,
        };

        const windowProps = {
            innerWidth: window.innerWidth || 0,
            innerHeight: window.innerHeight || 0,
            outerWidth: window.outerWidth || 0,
            outerHeight: window.outerHeight || 0,
            devicePixelRatio: window.devicePixelRatio || 1.0,
            screenX: window.screenX || 0,
            screenY: window.screenY || 0,
            screenLeft: window.screenLeft || 0,
            screenTop: window.screenTop || 0,
            isSecureContext: !!window.isSecureContext,
            crossOriginIsolated: !!window.crossOriginIsolated,
            windowOrientation: typeof window.orientation !== 'undefined' ? window.orientation : null,
        };

        return { screen: screenData, windowProps: windowProps };
    }

    // 4. WebGL 渲染器与着色器参数采集
    function collectWebGL(version = 1) {
        const canvas = document.createElement('canvas');
        canvas.width = 16;
        canvas.height = 16;
        const contextNames = version === 2
            ? ['webgl2', 'experimental-webgl2']
            : ['webgl', 'experimental-webgl'];

        let gl = null;
        for (const name of contextNames) {
            try {
                gl = canvas.getContext(name);
                if (gl) break;
            } catch (e) { }
        }

        if (!gl) {
            return { supported: false };
        }

        const debugInfo = gl.getExtension('WEBGL_debug_renderer_info');
        const unmaskedVendor = debugInfo ? gl.getParameter(debugInfo.UNMASKED_VENDOR_WEBGL) : null;
        const unmaskedRenderer = debugInfo ? gl.getParameter(debugInfo.UNMASKED_RENDERER_WEBGL) : null;

        const safeGet = (p) => {
            try {
                const val = gl.getParameter(p);
                if (val instanceof Float32Array || val instanceof Int32Array) {
                    return Array.from(val);
                }
                return val;
            } catch (e) {
                return null;
            }
        };

        const extensions = gl.getSupportedExtensions() || [];

        return {
            supported: true,
            versionString: gl.getParameter(gl.VERSION),
            shadingLanguageVersion: gl.getParameter(gl.SHADING_LANGUAGE_VERSION),
            vendor: gl.getParameter(gl.VENDOR),
            renderer: gl.getParameter(gl.RENDERER),
            unmaskedVendor: unmaskedVendor,
            unmaskedRenderer: unmaskedRenderer,
            maxTextureSize: safeGet(gl.MAX_TEXTURE_SIZE),
            maxRenderbufferSize: safeGet(gl.MAX_RENDERBUFFER_SIZE),
            maxViewportDims: safeGet(gl.MAX_VIEWPORT_DIMS),
            maxVertexAttribs: safeGet(gl.MAX_VERTEX_ATTRIBS),
            maxVertexUniformVectors: safeGet(gl.MAX_VERTEX_UNIFORM_VECTORS),
            maxVaryingVectors: safeGet(gl.MAX_VARYING_VECTORS),
            maxCombinedTextureImageUnits: safeGet(gl.MAX_COMBINED_TEXTURE_IMAGE_UNITS),
            maxVertexTextureImageUnits: safeGet(gl.MAX_VERTEX_TEXTURE_IMAGE_UNITS),
            maxTextureImageUnits: safeGet(gl.MAX_TEXTURE_IMAGE_UNITS),
            maxFragmentUniformVectors: safeGet(gl.MAX_FRAGMENT_UNIFORM_VECTORS),
            aliasedLineWidthRange: safeGet(gl.ALIASED_LINE_WIDTH_RANGE),
            aliasedPointSizeRange: safeGet(gl.ALIASED_POINT_SIZE_RANGE),
            redBits: safeGet(gl.RED_BITS),
            greenBits: safeGet(gl.GREEN_BITS),
            blueBits: safeGet(gl.BLUE_BITS),
            alphaBits: safeGet(gl.ALPHA_BITS),
            depthBits: safeGet(gl.DEPTH_BITS),
            stencilBits: safeGet(gl.STENCIL_BITS),
            extensionsCount: extensions.length,
            extensions: extensions,
        };
    }

    // 5. Canvas 2D 指纹采集 (文本、Emoji、渐变复合渲染)
    async function collectCanvas2D() {
        const canvas = document.createElement('canvas');
        canvas.width = 300;
        canvas.height = 100;
        const ctx = canvas.getContext('2d');
        if (!ctx) {
            return { supported: false };
        }

        ctx.textBaseline = 'top';
        ctx.font = "14px 'Arial', 'PingFang SC', sans-serif";
        ctx.textBaseline = 'alphabetic';
        ctx.fillStyle = '#f60';
        ctx.fillRect(125, 1, 62, 20);

        ctx.fillStyle = '#069';
        ctx.font = '16px serif';
        ctx.fillText('KunKun Probe 🚀 17m.my (Soul/WeChat) 🐱‍👤 !?#@', 2, 25);

        ctx.fillStyle = 'rgba(102, 204, 0, 0.7)';
        ctx.font = '18px monospace';
        ctx.fillText('CanvasFingerprint-v2', 4, 60);

        // 绘制彩色渐变
        const gradient = ctx.createLinearGradient(0, 0, canvas.width, 0);
        gradient.addColorStop(0, 'red');
        gradient.addColorStop(0.5, 'green');
        gradient.addColorStop(1, 'blue');
        ctx.fillStyle = gradient;
        ctx.fillRect(0, 80, canvas.width, 15);

        // 测量字体
        const metrics = ctx.measureText('KunKun Probe 17m.my');
        const textMetrics = {
            width: metrics.width,
            actualBoundingBoxAscent: metrics.actualBoundingBoxAscent || null,
            actualBoundingBoxDescent: metrics.actualBoundingBoxDescent || null,
        };

        const dataUrl = canvas.toDataURL('image/png');
        const hash = await sha256(dataUrl);

        return {
            supported: true,
            hash: hash,
            dataUrlLength: dataUrl.length,
            textMetrics: textMetrics,
        };
    }

    // 6. Web Audio 声卡音频指纹采集
    async function collectAudio() {
        const AudioCtx = window.OfflineAudioContext || window.webkitOfflineAudioContext;
        if (!AudioCtx) {
            return { supported: false };
        }

        try {
            const context = new AudioCtx(1, 44100, 44100);
            const oscillator = context.createOscillator();
            oscillator.type = 'triangle';
            oscillator.frequency.setValueAtTime(10000, context.currentTime);

            const compressor = context.createDynamicsCompressor();
            compressor.threshold.setValueAtTime(-50, context.currentTime);
            compressor.knee.setValueAtTime(40, context.currentTime);
            compressor.ratio.setValueAtTime(12, context.currentTime);
            compressor.attack.setValueAtTime(0, context.currentTime);
            compressor.release.setValueAtTime(0.25, context.currentTime);

            oscillator.connect(compressor);
            compressor.connect(context.destination);
            oscillator.start(0);

            const renderedBuffer = await context.startRendering();
            const channelData = renderedBuffer.getChannelData(0);

            // 计算特征采样段的和与哈希
            let sum = 0;
            const sliceData = [];
            for (let i = 4500; i < 5000; i++) {
                sum += Math.abs(channelData[i]);
                sliceData.push(channelData[i].toFixed(6));
            }

            const audioHash = await sha256(sliceData.join(','));

            return {
                supported: true,
                sampleRate: context.sampleRate,
                audioSum: sum,
                audioHash: audioHash,
            };
        } catch (e) {
            return { supported: false, error: e.message };
        }
    }

    // 7. 宿主 APP JSBridge 与内嵌环境探测 (微信/QQ/Soul/抖音/小红书/支付宝等)
    function collectHostApp() {
        const ua = navigator.userAgent || '';
        const uaLower = ua.toLowerCase();

        // 微信环境探测
        const wechatDetected = typeof window.WeixinJSBridge !== 'undefined'
            || typeof window.__wxjs_environment !== 'undefined'
            || uaLower.includes('micromessenger');

        // QQ 环境探测
        const qqDetected = typeof window.mqq !== 'undefined'
            || typeof window.qbrowser !== 'undefined'
            || uaLower.includes('qq/')
            || uaLower.includes('mqqbrowser');

        // Soul 环境探测 (重点)
        const soulAppDetected = typeof window.SoulApp !== 'undefined'
            || typeof window.soulBegin !== 'undefined'
            || typeof window.SoulClient !== 'undefined'
            || typeof window.soulJSBridge !== 'undefined'
            || typeof window.soul_native !== 'undefined'
            || typeof window.__ENTRY_FAN_DEVICE__ !== 'undefined'
            || typeof window.__OUTER_UA__ !== 'undefined'
            || typeof window.AEJSBridgeSync !== 'undefined'
            || typeof window.SoulEventCenter !== 'undefined'
            || uaLower.includes('soulapp')
            || uaLower.includes('soulbegin');

        // 抖音/今日头条环境探测
        const douyinDetected = typeof window.ToutiaoJSBridge !== 'undefined'
            || typeof window.bytedance !== 'undefined'
            || uaLower.includes('bytedance')
            || uaLower.includes('aweme')
            || uaLower.includes('douyin');

        // 小红书环境探测
        const xiaohongshuDetected = typeof window.RedBookJSBridge !== 'undefined'
            || uaLower.includes('redbook')
            || uaLower.includes('xhs');

        // 支付宝环境探测
        const alipayDetected = typeof window.AlipayJSBridge !== 'undefined'
            || uaLower.includes('alipay');

        // 提取已存在的注入式原生桥接对象详细签名
        const injectedObjects = [];
        const candidateProps = [
            'WeixinJSBridge', '__wxjs_environment', 'wx',
            'mqq', 'qbrowser', 'TencentGdt',
            'SoulApp', 'soulBegin', 'SoulClient', 'soulJSBridge', 'soul_native', '__ENTRY_FAN_DEVICE__', '__OUTER_UA__',
            'ToutiaoJSBridge', 'bytedance', 'tt',
            'RedBookJSBridge', 'xhs',
            'AlipayJSBridge',
            'Quark', 'ucweb', 'baidubox'
        ];

        for (const prop of candidateProps) {
            if (typeof window[prop] !== 'undefined') {
                injectedObjects.push({
                    name: prop,
                    type: typeof window[prop],
                    isFunction: typeof window[prop] === 'function',
                });
            }
        }

        // 检查 webkit messageHandlers
        let webkitHandlers = [];
        try {
            if (window.webkit && window.webkit.messageHandlers) {
                webkitHandlers = Object.keys(window.webkit.messageHandlers);
            }
        } catch (e) { }

        // Soul Android 真实注入对象（来自 Soul 6.38.0 APK 逆向：com.walid.jsbridge）
        // - AEJSBridgeSync / ANDROID_OBJECT_NAME：addJavascriptInterface 注入的 Java 对象，页面脚本执行前即存在
        // - AEJSBridge / SoulEventCenter：onPageFinished(progress=100) 后 evaluateJavascript 注入
        const soulRealCandidates = ['AEJSBridgeSync', 'ANDROID_OBJECT_NAME', 'AEJSBridge', 'SoulEventCenter', '__soulPindaNative__', 'NativeBridge'];
        const soulRealObjects = {};
        for (const prop of soulRealCandidates) {
            soulRealObjects[prop] = describeGlobal(prop);
        }

        return {
            bridges: {
                wechatDetected: wechatDetected,
                qqDetected: qqDetected,
                soulAppDetected: soulAppDetected,
                douyinDetected: douyinDetected,
                xiaohongshuDetected: xiaohongshuDetected,
                alipayDetected: alipayDetected,
            },
            soulDetails: {
                hasSoulApp: typeof window.SoulApp !== 'undefined',
                hasSoulDevice: typeof window.__ENTRY_FAN_DEVICE__ !== 'undefined',
                hasOuterUA: typeof window.__OUTER_UA__ !== 'undefined',
                hasSoulJSBridge: typeof window.soulJSBridge !== 'undefined',
                hasSoulNative: typeof window.soul_native !== 'undefined',
                hasAEJSBridgeSync: typeof window.AEJSBridgeSync !== 'undefined',
                hasAndroidObjectName: typeof window.ANDROID_OBJECT_NAME !== 'undefined',
                hasAEJSBridge: typeof window.AEJSBridge !== 'undefined',
                hasSoulEventCenter: typeof window.SoulEventCenter !== 'undefined',
                nativeSoulPageTrackId: typeof window.nativeSoulPageTrackId !== 'undefined' ? String(window.nativeSoulPageTrackId) : null,
                browserTiming: typeof window.BrowserTiming !== 'undefined' ? JSON.parse(JSON.stringify(window.BrowserTiming)) : null,
                canIUseResult: (() => {
                    try {
                        return window.AEJSBridgeSync ? window.AEJSBridgeSync.dispatchSync('action_base_canIUse', '{}') : null;
                    } catch (e) { return String(e); }
                })(),
                engineInfoResult: (() => {
                    try {
                        return window.AEJSBridgeSync ? window.AEJSBridgeSync.dispatchSync('action_base_getEngineInfo', '{}') : null;
                    } catch (e) { return String(e); }
                })(),
                earlySnapshot: EARLY_HOST_SNAPSHOT,
                bridgeReadyEventAt: bridgeReadyEventAt,
                realObjects: soulRealObjects,
            },
            injectedObjects: injectedObjects,
            webkitHandlers: webkitHandlers,
            nonStandardGlobals: collectNonStandardGlobals(),
            documentChildren: (() => {
                try {
                    return Array.from(document.documentElement.children).map((el) => ({
                        tag: el.tagName,
                        id: el.id || '',
                        style: el.getAttribute('style') || '',
                        src: el.getAttribute('src') || '',
                    }));
                } catch (e) { return []; }
            })(),
        };
    }

    // 描述某个全局对象的形态（Java 注入对象：typeof=object，方法名可枚举，toString 为 [object Object]）
    function describeGlobal(prop) {
        try {
            if (!(prop in window)) return { exists: false };
            const value = window[prop];
            const info = { exists: true, type: typeof value };
            try { info.ownKeys = Object.getOwnPropertyNames(value).slice(0, 60); } catch (e) { info.ownKeys = []; }
            try { info.enumKeys = Object.keys(value).slice(0, 60); } catch (e) { info.enumKeys = []; }
            try { info.protoKeys = Object.getOwnPropertyNames(Object.getPrototypeOf(value) || {}).slice(0, 60); } catch (e) { info.protoKeys = []; }
            try { info.stringTag = Object.prototype.toString.call(value); } catch (e) { }
            try { info.stringValue = String(value).slice(0, 200); } catch (e) { info.stringValue = '<throws>'; }
            try {
                const desc = Object.getOwnPropertyDescriptor(window, prop);
                info.descriptor = desc ? { configurable: desc.configurable, enumerable: desc.enumerable, writable: desc.writable, hasGetter: !!desc.get } : null;
            } catch (e) { }
            const methods = {};
            const keys = new Set([].concat(info.ownKeys || [], info.enumKeys || []));
            keys.forEach((k) => {
                try {
                    if (typeof value[k] === 'function') {
                        methods[k] = Function.prototype.toString.call(value[k]).slice(0, 160);
                    }
                } catch (e) { methods[k] = '<throws>'; }
            });
            info.methods = methods;
            return info;
        } catch (e) {
            return { exists: 'error', error: String(e && e.message || e) };
        }
    }

    // 对比干净 iframe 的 window，枚举宿主 APP 注入的非标准全局变量
    function collectNonStandardGlobals() {
        const result = { list: [], error: '' };
        let frame = null;
        try {
            frame = document.createElement('iframe');
            frame.style.display = 'none';
            document.documentElement.appendChild(frame);
            const cleanKeys = new Set(Object.getOwnPropertyNames(frame.contentWindow));
            const ignore = new Set(['KunKunProbe', 'onProbeComplete']);
            Object.getOwnPropertyNames(window).forEach((key) => {
                if (cleanKeys.has(key) || ignore.has(key)) return;
                let type = 'unknown';
                try { type = typeof window[key]; } catch (e) { type = '<throws>'; }
                result.list.push({ name: key, type: type });
            });
        } catch (e) {
            result.error = String(e && e.message || e);
        } finally {
            try { frame && frame.remove(); } catch (e) { }
        }
        return result;
    }

    // 等待宿主在 onPageFinished 注入的桥接对象（Soul: AEJSBridge），最多等待 timeoutMs
    function waitForHostBridges(timeoutMs) {
        return new Promise((resolve) => {
            const started = Date.now();
            const tick = () => {
                if (typeof window.AEJSBridge !== 'undefined' || Date.now() - started >= timeoutMs) {
                    resolve(Date.now() - started);
                    return;
                }
                setTimeout(tick, 100);
            };
            tick();
        });
    }

    // 8. 电池与网络连接状态
    async function collectBatteryAndConnection() {
        const nav = window.navigator || {};
        let batteryData = { supported: false };
        if (typeof nav.getBattery === 'function') {
            try {
                const batt = await nav.getBattery();
                batteryData = {
                    supported: true,
                    charging: batt.charging,
                    level: batt.level,
                    chargingTime: batt.chargingTime,
                    dischargingTime: batt.dischargingTime,
                };
            } catch (e) {
                batteryData = { supported: false, error: e.message };
            }
        }

        const conn = nav.connection || nav.mozConnection || nav.webkitConnection;
        const connectionData = conn ? {
            supported: true,
            effectiveType: conn.effectiveType || null,
            downlink: conn.downlink || null,
            rtt: conn.rtt || null,
            saveData: !!conn.saveData,
            type: conn.type || null,
        } : { supported: false };

        return { battery: batteryData, connection: connectionData };
    }

    // 9. 触摸与传感器支持
    function collectTouchAndSensors() {
        const nav = window.navigator || {};
        const touch = {
            hasTouch: 'ontouchstart' in window || (nav.maxTouchPoints > 0),
            maxTouchPoints: nav.maxTouchPoints || 0,
            hasTouchEvent: typeof window.TouchEvent !== 'undefined',
        };

        const sensors = {
            hasDeviceOrientation: 'DeviceOrientationEvent' in window,
            hasDeviceMotion: 'DeviceMotionEvent' in window,
            hasAccelerometer: 'Accelerometer' in window,
        };

        return { touch: touch, sensors: sensors };
    }

    // 10. 自动化反爬与 Headless 痕迹探测
    function collectAutomation() {
        const nav = window.navigator || {};
        return {
            webdriver: !!nav.webdriver,
            hasCallPhantom: 'callPhantom' in window || '_phantom' in window,
            hasNightmare: '__nightmare' in window,
            hasSelenium: '__selenium_evaluate' in window || 'domAutomation' in window,
            hasHeadlessUA: /HeadlessChrome/i.test(nav.userAgent || ''),
            documentElementWebdriver: !!(document.documentElement && document.documentElement.getAttribute('webdriver')),
        };
    }

    // 11. 常见系统字体探测
    function collectFonts() {
        const baseFonts = ['monospace', 'sans-serif', 'serif'];
        const testString = 'mmmmmmmmmmlli';
        const testSize = '72px';
        const h = document.getElementsByTagName('body')[0] || document.documentElement;

        const baseCanvas = document.createElement('canvas');
        const baseCtx = baseCanvas.getContext('2d');
        if (!baseCtx) return [];

        const getWidth = (fontName, baseFont) => {
            baseCtx.font = `${testSize} '${fontName}',${baseFont}`;
            return baseCtx.measureText(testString).width;
        };

        const candidateFonts = [
            'PingFang SC',
            'Hiragino Sans GB',
            'Microsoft YaHei',
            'Helvetica Neue',
            'Roboto',
            'San Francisco',
            'Segoe UI',
            'Consolas',
            'Menlo',
            'Arial',
            'SimSun'
        ];

        const detected = [];
        for (const font of candidateFonts) {
            let matched = false;
            for (const base of baseFonts) {
                baseCtx.font = `${testSize} ${base}`;
                const defaultWidth = baseCtx.measureText(testString).width;
                const testWidth = getWidth(font, base);
                if (testWidth !== defaultWidth) {
                    matched = true;
                    break;
                }
            }
            if (matched) {
                detected.push(font);
            }
        }
        return detected;
    }

    // 12. 外设枚举采集
    async function collectMediaDevices() {
        const nav = window.navigator || {};
        if (!nav.mediaDevices || typeof nav.mediaDevices.enumerateDevices !== 'function') {
            return { supported: false };
        }
        try {
            const devices = await nav.mediaDevices.enumerateDevices();
            const counts = { audioinput: 0, audiooutput: 0, videoinput: 0 };
            for (const d of devices) {
                if (counts[d.kind] !== undefined) {
                    counts[d.kind]++;
                }
            }
            return { supported: true, total: devices.length, counts: counts };
        } catch (e) {
            return { supported: false, error: e.message };
        }
    }

    // 13. 时区与国际化环境探测 (Intl & Timezone，对齐顶象防时区穿帮检测)
    function collectIntlAndTimezone() {
        let timezone = null;
        let locale = null;
        let calendar = null;
        try {
            const dtf = Intl.DateTimeFormat();
            const opts = dtf.resolvedOptions();
            timezone = opts.timeZone || null;
            locale = opts.locale || null;
            calendar = opts.calendar || null;
        } catch (e) { }

        let numberFormat = null;
        try {
            numberFormat = new Intl.NumberFormat().format(1000.5);
        } catch (e) { }

        const timezoneOffset = new Date().getTimezoneOffset();

        return {
            timezone: timezone,
            timezoneOffset: timezoneOffset,
            locale: locale,
            calendar: calendar,
            numberFormat: numberFormat,
        };
    }

    // 14. 多仓本地存储与沙盒状态 (Multi-Storage，对齐顶象多仓设备持久化探测)
    function collectMultiStorage() {
        let localStorageStatus = 'unsupported';
        try {
            const testKey = '__probe_test_' + Date.now();
            window.localStorage.setItem(testKey, '1');
            const val = window.localStorage.getItem(testKey);
            window.localStorage.removeItem(testKey);
            localStorageStatus = (val === '1') ? 'writable' : 'read_only';
        } catch (e) {
            localStorageStatus = (e && e.name === 'SecurityError') ? 'blocked' : 'error';
        }

        let sessionStorageStatus = 'unsupported';
        try {
            const testKey = '__probe_test_' + Date.now();
            window.sessionStorage.setItem(testKey, '1');
            const val = window.sessionStorage.getItem(testKey);
            window.sessionStorage.removeItem(testKey);
            sessionStorageStatus = (val === '1') ? 'writable' : 'read_only';
        } catch (e) {
            sessionStorageStatus = (e && e.name === 'SecurityError') ? 'blocked' : 'error';
        }

        return {
            localStorage: localStorageStatus,
            sessionStorage: sessionStorageStatus,
            indexedDB: typeof window.indexedDB !== 'undefined',
            openDatabase: typeof window.openDatabase !== 'undefined',
            cacheStorage: typeof window.caches !== 'undefined',
            serviceWorker: typeof navigator.serviceWorker !== 'undefined',
            sharedWorker: typeof window.SharedWorker !== 'undefined',
        };
    }

    // 15. WebRTC 候选网络链路嗅探 (WebRTC Leak，对齐顶象内网 IP/候选嗅探)
    async function collectWebRTC() {
        const RTCPeer = window.RTCPeerConnection || window.webkitRTCPeerConnection || window.mozRTCPeerConnection;
        if (!RTCPeer) {
            return { supported: false, candidates: [] };
        }

        return new Promise((resolve) => {
            const candidates = [];
            let pc = null;
            let isDone = false;

            const cleanup = () => {
                if (isDone) return;
                isDone = true;
                if (pc) {
                    try { pc.close(); } catch (e) { }
                }
                resolve({
                    supported: true,
                    candidateCount: candidates.length,
                    candidates: candidates,
                });
            };

            // 800ms 强制超时，绝不阻塞整个探针主流程
            const timer = setTimeout(cleanup, 800);

            try {
                pc = new RTCPeer({ iceServers: [{ urls: 'stun:stun.l.google.com:19302' }] });
                pc.createDataChannel('probe');
                pc.onicecandidate = (e) => {
                    if (e && e.candidate && e.candidate.candidate) {
                        candidates.push(e.candidate.candidate);
                    } else if (!e || !e.candidate) {
                        clearTimeout(timer);
                        cleanup();
                    }
                };
                pc.createOffer()
                    .then(offer => pc.setLocalDescription(offer))
                    .catch(() => cleanup());
            } catch (e) {
                clearTimeout(timer);
                resolve({ supported: true, error: e.message, candidates: [] });
            }
        });
    }

    // 16. 原生函数防篡改与 Hook 深度检测 (Anti-Tamper & Prototype Integrity)
    function collectAntiTamper() {
        const nav = window.navigator || {};

        // 1. Function.prototype.toString 完整度检查
        let toStringIntegrity = false;
        try {
            toStringIntegrity = Function.prototype.toString.toString() === 'function toString() { [native code] }';
        } catch (e) { }

        // 2. 关键原生方法 native code 检查
        const checkNative = (fn) => {
            try {
                if (!fn) return 'undefined';
                const s = Function.prototype.toString.call(fn);
                return /\{\s*\[native code\]\s*\}/.test(s) ? 'native' : 'tampered';
            } catch (e) {
                return 'error';
            }
        };

        const nativeChecks = {
            toDataURL: checkNative(HTMLCanvasElement.prototype.toDataURL),
            createOscillator: window.AudioContext ? checkNative(AudioContext.prototype.createOscillator) : 'unavailable',
            getParameter: window.WebGLRenderingContext ? checkNative(WebGLRenderingContext.prototype.getParameter) : 'unavailable',
            fetch: checkNative(window.fetch),
            setTimeout: checkNative(window.setTimeout),
        };

        // 3. 原生属性描述符检查 (以 webdriver 为例，原生在原型链上，直接在实例上多为补环境注入)
        let webdriverOwnProp = false;
        let webdriverDescriptor = null;
        try {
            webdriverOwnProp = Object.prototype.hasOwnProperty.call(nav, 'webdriver');
            const desc = Object.getOwnPropertyDescriptor(Navigator.prototype, 'webdriver')
                || Object.getOwnPropertyDescriptor(nav, 'webdriver');
            if (desc) {
                webdriverDescriptor = {
                    configurable: !!desc.configurable,
                    enumerable: !!desc.enumerable,
                    hasGetter: typeof desc.get === 'function',
                };
            }
        } catch (e) { }

        // 4. Selenium / ChromeDriver cdc_ 变量探测
        let cdcCount = 0;
        try {
            for (const k in window) {
                if (/^(cdc_|\$cdc_)/.test(k)) cdcCount++;
            }
            for (const k in document) {
                if (/^(cdc_|\$cdc_)/.test(k)) cdcCount++;
            }
        } catch (e) { }

        const isTampered = !toStringIntegrity
            || Object.values(nativeChecks).some(v => v === 'tampered')
            || webdriverOwnProp
            || cdcCount > 0;

        return {
            isTampered: isTampered,
            toStringIntegrity: toStringIntegrity,
            nativeChecks: nativeChecks,
            webdriverOwnProp: webdriverOwnProp,
            webdriverDescriptor: webdriverDescriptor,
            cdcCount: cdcCount,
        };
    }

    // 17. Blink / WebKit 内核特有全局对象与运行上下文 (Blink Quirks & Context)
    function collectBlinkQuirks() {
        const hasChrome = typeof window.chrome !== 'undefined';
        let chromeProps = [];
        if (hasChrome && typeof window.chrome === 'object') {
            try {
                chromeProps = Object.keys(window.chrome);
            } catch (e) { }
        }

        let cssSupports = {};
        if (window.CSS && typeof window.CSS.supports === 'function') {
            try {
                cssSupports = {
                    backdropFilter: CSS.supports('backdrop-filter', 'blur(10px)'),
                    webkitBackdropFilter: CSS.supports('-webkit-backdrop-filter', 'blur(10px)'),
                    webkitOverflowScrolling: CSS.supports('-webkit-overflow-scrolling', 'touch'),
                };
            } catch (e) { }
        }

        let memory = null;
        if (window.performance && window.performance.memory) {
            try {
                const m = window.performance.memory;
                memory = {
                    jsHeapSizeLimit: m.jsHeapSizeLimit,
                    totalJSHeapSize: m.totalJSHeapSize,
                    usedJSHeapSize: m.usedJSHeapSize,
                };
            } catch (e) { }
        }

        return {
            hasChrome: hasChrome,
            chromeProps: chromeProps,
            hasApplePaySession: typeof window.ApplePaySession !== 'undefined',
            isIframe: window.self !== window.top,
            historyLength: window.history ? window.history.length : 0,
            documentCompatMode: document.compatMode || null,
            cssSupports: cssSupports,
            performanceMemory: memory,
        };
    }

    // 18. 顶象 (DingXiang) 专属探测与 dxToken 捕获 (针对 17m.my 等集成站点)
    function collectDingXiang() {
        let dxToken = null;
        let hasDingXiangScript = false;

        try {
            // 查找 token
            if (typeof window._constid_token === 'string') {
                dxToken = window._constid_token;
            } else if (typeof window.dxToken === 'string') {
                dxToken = window.dxToken;
            } else if (window._dx && typeof window._dx.token === 'string') {
                dxToken = window._dx.token;
            }

            // 检查外部脚本引入
            const scripts = document.getElementsByTagName('script');
            for (let i = 0; i < scripts.length; i++) {
                const src = scripts[i].src || '';
                if (src.includes('dingxiang-inc.com') || src.includes('constid-js') || src.includes('ctu-group')) {
                    hasDingXiangScript = true;
                    break;
                }
            }
        } catch (e) { }

        return {
            hasDingXiangScript: hasDingXiangScript,
            dxToken: dxToken,
            hasDxGlobal: typeof window._dx !== 'undefined',
            hasConstID: typeof window.ConstID !== 'undefined' || typeof window._constid !== 'undefined',
        };
    }

    // 全量执行探测并上报服务端
    async function runProbe(options = {}) {
        const startTime = performance.now();
        const sessionId = generateSessionId();
        const clientTimestamp = Date.now();

        if (options.onProgress) options.onProgress('正在采集 Navigator 与 Client Hints...');
        const navigatorData = collectNavigator();
        const userAgentData = await collectUserAgentData();

        if (options.onProgress) options.onProgress('正在采集屏幕与视口特性...');
        const { screen, windowProps } = collectScreenAndWindow();

        if (options.onProgress) options.onProgress('正在采集 WebGL 图形管线...');
        const webgl = collectWebGL(1);
        const webgl2 = collectWebGL(2);

        if (options.onProgress) options.onProgress('正在渲染 Canvas 2D 指纹...');
        const canvas2d = await collectCanvas2D();

        if (options.onProgress) options.onProgress('正在采集 Web Audio 声卡指纹...');
        const audio = await collectAudio();

        if (options.onProgress) options.onProgress('正在探测宿主 APP 与 JSBridge 环境...');
        const bridgeWaitMs = await waitForHostBridges(options.bridgeWaitMs || 3000);
        const hostApp = collectHostApp();
        hostApp.bridgeWaitMs = bridgeWaitMs;

        if (options.onProgress) options.onProgress('正在检测移动端传感器与电池...');
        const { battery, connection } = await collectBatteryAndConnection();
        const { touch, sensors } = collectTouchAndSensors();

        if (options.onProgress) options.onProgress('正在检测反爬与字体环境...');
        const automation = collectAutomation();
        const fonts = collectFonts();
        const mediaDevices = await collectMediaDevices();

        if (options.onProgress) options.onProgress('正在采集时区与多仓存储状态...');
        const intlData = collectIntlAndTimezone();
        const storageData = collectMultiStorage();

        if (options.onProgress) options.onProgress('正在探测 WebRTC 与防篡改痕迹 (顶象对齐)...');
        const webrtcData = await collectWebRTC();
        const antiTamperData = collectAntiTamper();
        const blinkQuirks = collectBlinkQuirks();
        const dingxiangData = collectDingXiang();

        const durationMs = Math.round((performance.now() - startTime) * 100) / 100;

        const payload = {
            sessionId: sessionId,
            clientTimestamp: clientTimestamp,
            durationMs: durationMs,
            navigator: navigatorData,
            userAgentData: userAgentData,
            screen: screen,
            windowProps: windowProps,
            webgl: webgl,
            webgl2: webgl2,
            canvas2d: canvas2d,
            audio: audio,
            hostApp: hostApp,
            battery: battery,
            connection: connection,
            touch: touch,
            sensors: sensors,
            automation: automation,
            fonts: fonts,
            mediaDevices: mediaDevices,
            intl: intlData,
            storage: storageData,
            webrtc: webrtcData,
            antiTamper: antiTamperData,
            blinkQuirks: blinkQuirks,
            dingxiang: dingxiangData,
        };

        if (options.onProgress) options.onProgress('正在同步指纹数据至服务器...');

        // 上报到服务端
        try {
            const endpoint = options.endpoint || '/api/probe/collect';
            const res = await fetch(endpoint, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                },
                body: JSON.stringify(payload),
            });
            const result = await res.json();
            return {
                success: true,
                payload: payload,
                serverResult: result,
            };
        } catch (e) {
            return {
                success: false,
                payload: payload,
                error: e.message,
            };
        }
    }

    // 挂载至全局
    global.KunKunProbe = {
        runProbe: runProbe,
        collectNavigator: collectNavigator,
        collectWebGL: collectWebGL,
        collectCanvas2D: collectCanvas2D,
        collectAudio: collectAudio,
        collectHostApp: collectHostApp,
        collectIntlAndTimezone: collectIntlAndTimezone,
        collectMultiStorage: collectMultiStorage,
        collectWebRTC: collectWebRTC,
        collectAntiTamper: collectAntiTamper,
        collectBlinkQuirks: collectBlinkQuirks,
        collectDingXiang: collectDingXiang,
    };

})(window);
