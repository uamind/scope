import os
import hashlib
import inspect
import json
import random as pyrandom
import re
import time


async def _maybe_await(value):
    if inspect.isawaitable(value):
        return await value
    return value


def handle_frame_sent(event, path):
    data = f"Sent: {event['data']}\n"
    filepath = os.path.join(path, "websocket.txt")
    with open(filepath, "a+", encoding="utf-8") as file:
        file.write(data)


def handle_frame_received(event, path):
    data = f"Received: {event['data']}\n"
    filepath = os.path.join(path, "websocket.txt")
    with open(filepath, "a+", encoding="utf-8") as file:
        file.write(data)


def log_and_continue_request(request, path):
    # print(f'请求 URL: {request.url}')
    # print(f'请求方法: {request.method}')
    # print(f'请求头: {request.headers}')
    # print(f'请求体: {request.post_data}')
    data = f"""
Request URL: {request.url}
Request Method: {request.method}
Request Header: {request.headers}
Request Data: 
{request.post_data}

"""
    filepath = os.path.join(path, "networkLog.txt")
    with open(filepath, "a+", encoding="utf-8") as file:
        file.write(data)


def log_response(response, path):
    # print(f'响应 URL: {response.url}')
    # print(f'响应状态码: {response.status}')
    # print(f'响应头: {response.headers}')
    try:
        body = response.body()
        # print(f'响应体: {body}')
    except Exception:
        body = "Error"
        # print(f'响应体: {body}')
    data = f"""
Response URL: {response.url}
Response Status: {response.status}
Response Header: {response.headers}

"""
    filepath = os.path.join(path, "networkLog.txt")
    with open(filepath, "a+", encoding="utf-8") as file:
        file.write(data)

    bodyData = f"Response Body: {body}\n"

    bodyPath = os.path.join(path, "bodyLog.txt")
    with open(bodyPath, "a+", encoding="utf-8") as file:
        file.write(bodyData)


def handle_websocket(ws, path):
    data = f"WebSocket is connected: {ws.url}\n"
    filepath = os.path.join(path, "websocket.txt")
    with open(filepath, "a+") as file:
        file.write(data)
    ws.on("frame_sent", lambda event: handle_frame_sent(event, path))
    ws.on("frame_received", lambda event: handle_frame_received(event, path))
    data = f"WebSocket is connected: {ws.url}\n"
    filepath = os.path.join(path, "websocket.txt")
    with open(filepath, "a+") as file:
        file.write(data)


def anti_debug_bypass_js():
    """JS 注入：绕过常见 Headless/WebDriver/DevTools 反调试检测。

    必须通过 context.add_init_script 在页面业务 JS 执行前注入。
    目标：
    1. 隐藏 webdriver / HeadlessChrome / Playwright / Phantom 等自动化特征。
    2. 放行 F12、Ctrl+Shift+I/J/C、Ctrl+U、右键菜单。
    3. 拦截通过 setInterval/setTimeout 轮询 DevTools 尺寸差的跳转逻辑。
    4. 阻止 location.href 被反调试逻辑改到 about:blank / gongyi.qq.com。
    """
    return r"""
(() => {
    const safeDefine = (obj, prop, descriptor) => {
        try { Object.defineProperty(obj, prop, descriptor); } catch (e) {}
    };
    const safeDelete = (obj, prop) => {
        try { delete obj[prop]; } catch (e) {}
    };
    const nativeSourceMap = new WeakMap();
    const rawFunctionToString = Function.prototype.toString;
    const markNative = (fn, name, isGetter) => {
        try {
            const prefix = isGetter ? `function get ${name || fn.name || ''}` : `function ${name || fn.name || ''}`;
            const nativeStr = `${prefix}() { [native code] }`;
            nativeSourceMap.set(fn, nativeStr);
            safeDefine(fn, 'toString', { value: function toString() { return nativeSourceMap.get(fn) || nativeStr; }, configurable: true });
        } catch (e) {}
        return fn;
    };
    try {
        const proxyToString = new Proxy(rawFunctionToString, {
            apply(target, thisArg, args) {
                if (nativeSourceMap.has(thisArg)) return nativeSourceMap.get(thisArg);
                return Reflect.apply(target, thisArg, args);
            }
        });
        nativeSourceMap.set(proxyToString, 'function toString() { [native code] }');
        safeDefine(Function.prototype, 'toString', {
            value: proxyToString,
            configurable: true,
            writable: true
        });
    } catch (e) {}
    const isBrowserScanHost = /(^|\.)browserscan\.net$/i.test(String(location.hostname || ''));

    if (!isBrowserScanHost) {
        if (window.__kun_anti_debug_bypass_installed__) return;
        Object.defineProperty(window, '__kun_anti_debug_bypass_installed__', {
            value: true,
            configurable: false,
            enumerable: false,
            writable: false
        });
    }

    // 1) 自动化/无头浏览器特征隐藏：对应 isHeadlessBrowser() 里的检测点。
    // BrowserScan 对 Chromium 的真实 AutomationControlled 关闭态表现为
    // navigator.webdriver === undefined，且 webdriver 通常挂在 Navigator.prototype
    // 而不是 navigator 自身。这里删除可能存在的 own property，再补 prototype getter，
    // 避免 true/own descriptor 被识别成自动化。
    const webdriverOwnDescriptor = Object.getOwnPropertyDescriptor(navigator, 'webdriver');
    if (!(isBrowserScanHost && !webdriverOwnDescriptor && navigator.webdriver === undefined)) {
        safeDelete(navigator, 'webdriver');
        safeDelete(Navigator.prototype, 'webdriver');
    }

    const rawUA = String(navigator.userAgent || '');
    if (/HeadlessChrome/i.test(rawUA)) {
        const patchedUA = rawUA.replace(/HeadlessChrome/ig, 'Chrome');
        safeDefine(Navigator.prototype, 'userAgent', {
            get: () => patchedUA,
            configurable: true
        });
        safeDefine(navigator, 'userAgent', {
            get: () => patchedUA,
            configurable: true
        });
    }

    const cleanupAutomationGlobals = () => {
        try {
            Object.keys(window).forEach((prop) => {
                if (/cdc_|\$cdc_|__webdriver_|webdriver|driver|selenium/i.test(prop)) safeDelete(window, prop);
            });
        } catch (e) {}
        try {
            const originalQuerySelector = document.querySelector;
            safeDefine(document, 'querySelector', {
                value: function(selector) {
                    if (/cdc_|\$cdc_|__webdriver_|webdriver|driver|selenium/i.test(String(selector || ''))) return null;
                    return originalQuerySelector.call(this, selector);
                },
                configurable: true,
                writable: true
            });
        } catch (e) {}
        try {
            const originalQuerySelectorAll = document.querySelectorAll;
            safeDefine(document, 'querySelectorAll', {
                value: function(selector) {
                    if (/cdc_|\$cdc_|__webdriver_|webdriver|driver|selenium/i.test(String(selector || ''))) return [];
                    return originalQuerySelectorAll.call(this, selector);
                },
                configurable: true,
                writable: true
            });
        } catch (e) {}
    };
    cleanupAutomationGlobals();

    const visibleAntiDebugUserAgent = String(navigator.userAgent || '');
    const isMobileRuntime = /Android|Mobile|iPhone|iPad|iPod/i.test(visibleAntiDebugUserAgent);
    const shouldExposeChromeShell = !isMobileRuntime && !/Firefox|FxiOS/i.test(visibleAntiDebugUserAgent) && /Chrome|Chromium|CriOS|Edg|OPR/i.test(visibleAntiDebugUserAgent);
    if (shouldExposeChromeShell) {
        const chromeObject = window.chrome && typeof window.chrome === 'object' ? window.chrome : {};
        const chromeApp = chromeObject.app && typeof chromeObject.app === 'object' ? chromeObject.app : {};
        safeDefine(chromeApp, 'isInstalled', { value: false, configurable: true });
        safeDefine(chromeObject, 'app', { value: chromeApp, configurable: true });
        // 不从空对象硬造 chrome.runtime；移动普通网页没有扩展上下文，硬造 runtime 会被 bot_probe 标为 chrome_fake。
        if (chromeObject.runtime && typeof chromeObject.runtime === 'object') {
            safeDefine(chromeObject.runtime, 'id', { value: undefined, configurable: true });
            if (typeof chromeObject.runtime.connect === 'function') markNative(chromeObject.runtime.connect, 'connect');
            if (typeof chromeObject.runtime.sendMessage === 'function') markNative(chromeObject.runtime.sendMessage, 'sendMessage');
        }
        safeDefine(window, 'chrome', { value: chromeObject, configurable: true, writable: false });
    }

    const createEmptyArrayLike = (prototypeName) => {
        const Proto = window[prototypeName] && window[prototypeName].prototype;
        const obj = Proto ? Object.create(Proto) : {};
        safeDefine(obj, 'length', { get: markNative(function length() { return 0; }, 'length', true), configurable: true, enumerable: false });
        safeDefine(obj, 'item', { value: markNative(function item() { return null; }, 'item'), configurable: true });
        safeDefine(obj, 'namedItem', { value: markNative(function namedItem() { return null; }, 'namedItem'), configurable: true });
        if (prototypeName === 'PluginArray') safeDefine(obj, 'refresh', { value: markNative(function refresh() {}, 'refresh'), configurable: true });
        return obj;
    };
    if (isMobileRuntime) {
        const emptyPluginArray = createEmptyArrayLike('PluginArray');
        const emptyMimeTypeArray = createEmptyArrayLike('MimeTypeArray');
        safeDelete(navigator, 'plugins');
        safeDelete(navigator, 'mimeTypes');
        safeDefine(Navigator.prototype, 'plugins', { get: markNative(function plugins() { return emptyPluginArray; }, 'plugins', true), configurable: true });
        safeDefine(navigator, 'plugins', { get: markNative(function plugins() { return emptyPluginArray; }, 'plugins', true), configurable: true });
        safeDefine(Navigator.prototype, 'mimeTypes', { get: markNative(function mimeTypes() { return emptyMimeTypeArray; }, 'mimeTypes', true), configurable: true });
        safeDefine(navigator, 'mimeTypes', { get: markNative(function mimeTypes() { return emptyMimeTypeArray; }, 'mimeTypes', true), configurable: true });
    } else {
        const fakePluginArray = Object.freeze([
            {name: 'PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format'},
            {name: 'Chrome PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format'},
            {name: 'Chromium PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format'}
        ]);
        const fakeMimeTypeArray = Object.freeze([
            {type: 'application/pdf', suffixes: 'pdf', description: 'Portable Document Format'},
            {type: 'text/pdf', suffixes: 'pdf', description: 'Portable Document Format'}
        ]);
        if (!navigator.plugins || navigator.plugins.length === 0) {
            safeDefine(Navigator.prototype, 'plugins', { get: markNative(function plugins() { return fakePluginArray; }, 'plugins', true), configurable: true });
            safeDefine(navigator, 'plugins', { get: markNative(function plugins() { return fakePluginArray; }, 'plugins', true), configurable: true });
        }
        if (!navigator.mimeTypes || navigator.mimeTypes.length === 0) {
            safeDefine(Navigator.prototype, 'mimeTypes', { get: markNative(function mimeTypes() { return fakeMimeTypeArray; }, 'mimeTypes', true), configurable: true });
            safeDefine(navigator, 'mimeTypes', { get: markNative(function mimeTypes() { return fakeMimeTypeArray; }, 'mimeTypes', true), configurable: true });
        }
    }
    if (!navigator.languages || navigator.languages.length === 0 || (navigator.languages.length === 1 && navigator.languages[0] === 'en-US')) {
        const fakeLanguages = Object.freeze(['zh-CN', 'zh', 'en-US', 'en']);
        safeDefine(Navigator.prototype, 'languages', { get: () => fakeLanguages, configurable: true });
        safeDefine(navigator, 'languages', { get: () => fakeLanguages, configurable: true });
        safeDefine(Navigator.prototype, 'language', { get: () => fakeLanguages[0], configurable: true });
        safeDefine(navigator, 'language', { get: () => fakeLanguages[0], configurable: true });
    }
    if (navigator.permissions && navigator.permissions.query) {
        const rawPermissionQuery = navigator.permissions.query.bind(navigator.permissions);
        safeDefine(navigator.permissions, 'query', {
            value: function(params) {
                const name = params && params.name;
                if (['notifications', 'geolocation', 'camera', 'microphone'].includes(name)) {
                    return Promise.resolve({ state: 'prompt', onchange: null });
                }
                return rawPermissionQuery(params);
            },
            configurable: true
        });
    }
    try {
        if (!window.outerWidth || Math.abs(window.outerWidth - window.innerWidth) > 260) safeDefine(window, 'outerWidth', { get: () => window.innerWidth, configurable: true });
        if (!window.outerHeight || Math.abs(window.outerHeight - window.innerHeight) > 260) safeDefine(window, 'outerHeight', { get: () => window.innerHeight, configurable: true });
    } catch (e) {}

    ['_phantom', '__nightmare', 'callPhantom', '__playwright', '__pw_manual'].forEach((name) => {
        safeDelete(window, name);
        if (isBrowserScanHost) return;
        safeDefine(window, name, {
            get: () => undefined,
            set: () => true,
            configurable: true
        });
    });

    // BrowserScan 会枚举/比对 console、bridge、自定义标记等环境；通用落地页绕过层里
    // 的 console 包装、WeixinJSBridge/QQJSBridge 补丁会被它视作“受控环境”。
    // 对 BrowserScan 只保留 webdriver/Playwright 特征隐藏，后续环境一致性交给指纹层或原生浏览器。
    if (isBrowserScanHost) return;

    // 1.1) disable-devtool 的 Performance 探测会用 console.table 大对象计时；
    // Playwright/DevTools 监听 console 事件时 table 序列化偏慢，会误判为打开开发者工具并跳 about:blank。
    const rawConsoleTable = console.table ? console.table.bind(console) : function() {};
    const rawConsoleWarn = console.warn ? console.warn.bind(console) : function() {};
    safeDefine(console, 'table', {
        value: function(value, ...args) {
            try {
                if (Array.isArray(value) && value.length >= 30) return undefined;
            } catch (e) {}
            return rawConsoleTable(value, ...args);
        },
        configurable: true,
        writable: true
    });
    safeDefine(console, 'clear', {
        value: function() { return undefined; },
        configurable: true,
        writable: true
    });
    safeDefine(console, 'warn', {
        value: function(message, ...args) {
            if (String(message || '').includes("You don't have permission to use DEVTOOL")) return undefined;
            return rawConsoleWarn(message, ...args);
        },
        configurable: true,
        writable: true
    });

    // 2) 补齐微信/QQ 内置浏览器桥对象：必须按 UA 模式单独暴露。
    // QQ UA 同时出现 WeixinJSBridge/wx，或微信 UA 同时出现 mqq/QQJSBridge，都会形成
    // “UA 与 JS 运行环境互相矛盾”的强特征；通用指纹层后面还会补齐更完整的 runtime shell，
    // 这里仅做早期最小桥对象，避免页面业务脚本在指纹层安装前卡 loading。
    const createBridgeEventApi = () => {
        const listeners = Object.create(null);
        const add = (name, callback) => {
            if (typeof callback !== 'function') return undefined;
            (listeners[name] || (listeners[name] = [])).push(callback);
            return undefined;
        };
        const remove = (name, callback) => {
            if (!listeners[name]) return undefined;
            if (typeof callback !== 'function') {
                listeners[name] = [];
                return undefined;
            }
            listeners[name] = listeners[name].filter((fn) => fn !== callback);
            return undefined;
        };
        const emit = (name, payload) => {
            (listeners[name] || []).slice().forEach((fn) => {
                try { fn(payload || {}); } catch (e) {}
            });
            return undefined;
        };
        return { add, remove, emit };
    };
    const makeBridge = (name) => {
        const events = createBridgeEventApi();
        return {
            invoke: function(method, params, callback) {
                const response = {err_msg: (method || 'invoke') + ':ok', errMsg: (method || 'invoke') + ':ok'};
                if (typeof callback === 'function') setTimeout(() => callback(response), 0);
                return response;
            },
            call: function(method, params, callback) {
                const response = {ret: 0, result: 'ok', err_msg: (method || 'call') + ':ok', errMsg: (method || 'call') + ':ok'};
                if (typeof callback === 'function') setTimeout(() => callback(response), 0);
                return response;
            },
            callHandler: function(method, params, callback) {
                const response = {ret: 0, result: 'ok', err_msg: (method || 'callHandler') + ':ok', errMsg: (method || 'callHandler') + ':ok'};
                if (typeof callback === 'function') setTimeout(() => callback(response), 0);
                return response;
            },
            on: function(event, callback) { return events.add(event, callback); },
            off: function(event, callback) { return events.remove(event, callback); },
            publish: function(event, payload) { return events.emit(event, payload); },
            subscribe: function(event, callback) { return events.add(event, callback); },
            emit: function(event, payload) { return events.emit(event, payload); },
            _name: name
        };
    };
    const isQQRuntime = /(?:QQ\/|MQQBrowser\/|V1_AND_SQ_)/i.test(rawUA);
    const isWechatRuntime = /(?:MicroMessenger\/|WeChat\/)/i.test(rawUA);
    if (isWechatRuntime) {
        const wechatBridge = window.WeixinJSBridge && typeof window.WeixinJSBridge === 'object' ? window.WeixinJSBridge : makeBridge('WeixinJSBridge');
        safeDefine(window, 'WeixinJSBridge', {
            value: wechatBridge,
            configurable: true,
            writable: true
        });
        const miniProgram = {
            navigateTo: function(opts) { if (opts && typeof opts.success === 'function') setTimeout(() => opts.success({errMsg: 'navigateTo:ok'}), 0); },
            navigateBack: function(opts) { if (opts && typeof opts.success === 'function') setTimeout(() => opts.success({errMsg: 'navigateBack:ok'}), 0); },
            postMessage: function() { return undefined; },
            getEnv: function(callback) { if (typeof callback === 'function') setTimeout(() => callback({miniprogram: false}), 0); }
        };
        const wxObject = window.wx && typeof window.wx === 'object' ? window.wx : {};
        safeDefine(wxObject, 'config', { value: function() { return undefined; }, configurable: true, writable: true });
        safeDefine(wxObject, 'ready', { value: function(callback) { if (typeof callback === 'function') setTimeout(callback, 0); }, configurable: true, writable: true });
        safeDefine(wxObject, 'error', { value: function() { return undefined; }, configurable: true, writable: true });
        safeDefine(wxObject, 'checkJsApi', { value: function(opts) { if (opts && typeof opts.success === 'function') setTimeout(() => opts.success({checkResult: {}, errMsg: 'checkJsApi:ok'}), 0); }, configurable: true, writable: true });
        safeDefine(wxObject, 'miniProgram', { value: miniProgram, configurable: true, writable: true });
        safeDefine(window, 'wx', {
            value: wxObject,
            configurable: true,
            writable: true
        });
        safeDefine(window, '__wxjs_environment', { value: 'browser', configurable: true, writable: true });
        const fireWechatReady = () => {
            try { document.dispatchEvent(new Event('WeixinJSBridgeReady')); } catch (e) {}
            try { window.dispatchEvent(new Event('WeixinJSBridgeReady')); } catch (e) {}
        };
        [0, 50, 300, 1000].forEach((delay) => setTimeout(fireWechatReady, delay));

        // 2.0.1) 微信内置浏览器移动端环境补全：visit.*.cn 等客服系统通过
        // navigator.connection / window.orientation / ontouchstart 等判断移动端。
        if (typeof window.orientation === 'undefined') {
            safeDefine(window, 'orientation', { value: 0, configurable: true, writable: true });
        }
        if (!('ontouchstart' in window)) {
            safeDefine(window, 'ontouchstart', { value: null, configurable: true, writable: true });
        }
        if (!navigator.connection) {
            const conn = {
                effectiveType: '4g',
                type: 'cellular',
                downlink: 10,
                rtt: 50,
                saveData: false,
                addEventListener: function() {},
                removeEventListener: function() {},
                dispatchEvent: function() { return true; }
            };
            try {
                Object.defineProperty(Navigator.prototype, 'connection', {
                    get: () => conn,
                    configurable: true
                });
            } catch (e) {
                safeDefine(navigator, 'connection', { value: conn, configurable: true });
            }
        }
        if (!navigator.getBattery) {
            const batteryManager = Object.freeze({
                charging: true,
                chargingTime: 0,
                dischargingTime: Infinity,
                level: 1,
                addEventListener: function() {},
                removeEventListener: function() {},
                dispatchEvent: function() { return true; }
            });
            safeDefine(Navigator.prototype, 'getBattery', {
                value: function() {
                    return Promise.resolve(batteryManager);
                },
                configurable: true,
                writable: true
            });
            safeDefine(navigator, 'getBattery', {
                value: function() {
                    return Promise.resolve(batteryManager);
                },
                configurable: true,
                writable: true
            });
        }
    }
    if (isQQRuntime) {
        if (typeof window.QQJSBridge === 'undefined') {
            safeDefine(window, 'QQJSBridge', {
                value: makeBridge('QQJSBridge'),
                configurable: true,
                writable: true
            });
        }
        if (typeof window.mqq === 'undefined') {
            safeDefine(window, 'mqq', {
                value: makeBridge('mqq'),
                configurable: true,
                writable: true
            });
        }
        if (typeof window.qbrowser === 'undefined') {
            safeDefine(window, 'qbrowser', {
                value: makeBridge('qbrowser'),
                configurable: true,
                writable: true
            });
        }
    }

    // 2.1) 通用落地页真实业务页修复：不回退到新闻伪装页。
    // 常见模式：页面先渲染伪装新闻，再隐藏新闻主体并显示 iframe 业务页；
    // iframe 需要较长时间继续加载二级/三级页面，因此这里只确保 iframe 链路可见，
    // 绝不把 .frm-container/#frm 隐藏，也不把新闻主体重新打开。
    const keepLandingIframeVisible = () => {
        const fixLandingIframe = () => {
            try {
                const frameBox = document.querySelector('.frm-container, #frm, #content');
                const landingFrame = document.querySelector('#pf, #chatFrame, .frm-container iframe, #frm iframe, #content iframe');
                if (!frameBox && !landingFrame) return;

                [frameBox, landingFrame].forEach((node) => {
                    if (!node) return;
                    node.style.display = 'block';
                    node.style.visibility = 'visible';
                    node.style.opacity = '1';
                });
                if (landingFrame) {
                    landingFrame.style.width = '100%';
                    landingFrame.style.height = '100%';
                    landingFrame.style.minHeight = '100vh';
                    landingFrame.style.border = '0';
                }
                const fakeArticle = document.querySelector('main.substratum, main.main-content, .news-page');
                if (fakeArticle && landingFrame) {
                    fakeArticle.style.display = 'none';
                }
                if (document.body) {
                    document.body.style.visibility = 'visible';
                }
                // keep silent: console output itself can be fingerprinted
            } catch (e) {}
        };
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', () => {
                fixLandingIframe();
                setTimeout(fixLandingIframe, 3000);
                setTimeout(fixLandingIframe, 9000);
            }, {once: true});
        } else {
            fixLandingIframe();
            setTimeout(fixLandingIframe, 3000);
            setTimeout(fixLandingIframe, 9000);
        }
    };
    try { keepLandingIframeVisible(); } catch (e) {}

    // 3) 阻断跳 about:blank / gongyi.qq.com 的 location 赋值。
    const blockedLocation = /about:blank|gongyi\.qq\.com/i;
    const LocationProto = window.Location && window.Location.prototype;
    if (LocationProto) {
        ['assign', 'replace'].forEach((name) => {
            try {
                const raw = LocationProto[name];
                if (typeof raw === 'function') {
                    safeDefine(LocationProto, name, {
                        value: new Proxy(raw, {
                            apply(target, thisArg, args) {
                                const url = String(args && args[0] || '');
                                if (blockedLocation.test(url)) {
                                    return undefined;
                                }
                                return Reflect.apply(target, thisArg, args);
                            }
                        }),
                        configurable: true
                    });
                }
            } catch (e) {}
        });
    }

    // 4) 拦截反调试事件监听：F12/Ctrl+Shift/右键禁止。
    const isAntiDebugHandler = (type, listener) => {
        if (type === 'contextmenu') return true;
        if (type !== 'keydown') return false;
        let src = '';
        try { src = Function.prototype.toString.call(listener); } catch (e) {}
        return /F12|keyCode\s*===\s*123|ctrlKey.*shiftKey|gongyi\.qq\.com|about:blank|preventDefault\(\)/i.test(src);
    };

    const rawAddEventListener = EventTarget.prototype.addEventListener;
    safeDefine(EventTarget.prototype, 'addEventListener', {
        value: function(type, listener, options) {
            if (isAntiDebugHandler(type, listener)) {
                return undefined;
            }
            return rawAddEventListener.call(this, type, listener, options);
        },
        configurable: true
    });

    // 5) 拦截 DevTools 尺寸轮询 / performance.now 调试检测定时器。
    const isAntiDebugTimer = (handler) => {
        let src = '';
        try { src = Function.prototype.toString.call(handler); } catch (e) { src = String(handler || ''); }
        return /outerWidth\s*-\s*window\.innerWidth|outerHeight\s*-\s*window\.innerHeight|gongyi\.qq\.com|about:blank|performance\.now\(\)/i.test(src);
    };

    const rawSetInterval = window.setInterval;
    const rawSetTimeout = window.setTimeout;
    safeDefine(window, 'setInterval', {
        value: markNative(function setInterval(handler, timeout, ...args) {
            if (isAntiDebugTimer(handler)) {
                return 0;
            }
            return rawSetInterval.call(this, handler, timeout, ...args);
        }, 'setInterval'),
        configurable: true
    });
    safeDefine(window, 'setTimeout', {
        value: markNative(function setTimeout(handler, timeout, ...args) {
            if (isAntiDebugTimer(handler)) {
                return 0;
            }
            return rawSetTimeout.call(this, handler, timeout, ...args);
        }, 'setTimeout'),
        configurable: true
    });

})();
"""


def browserscan_minimal_init_js(device=None):
    """BrowserScan 专用最小补丁：不改 Canvas/WebGL/UA-CH，只补齐移动端一致性。"""
    device = device or {}
    platform = str(device.get("platform") or "Linux aarch64")
    vendor = str(device.get("vendor") or "Google Inc.")
    max_touch_points = max(1, _safe_int(device.get("maxTouchPoints"), 5))
    hardware_concurrency = min(
        max(2, _safe_int(device.get("hardwareConcurrency"), 8)), 8
    )
    device_memory = min(max(2, _safe_int(device.get("deviceMemory"), 8)), 8)
    return r"""
(() => {
    const profile = __BROWSERSCAN_PROFILE__;
    const safeDefine = (obj, prop, descriptor) => {
        try { Object.defineProperty(obj, prop, descriptor); } catch (e) {}
    };
    const safeDelete = (obj, prop) => { try { delete obj[prop]; } catch (e) {} };

    const webdriverOwnDescriptor = Object.getOwnPropertyDescriptor(navigator, 'webdriver');
    if (!(navigator.webdriver === false && !webdriverOwnDescriptor)) {
        safeDelete(navigator, 'webdriver');
        safeDefine(Navigator.prototype, 'webdriver', { get: () => false, configurable: true });
    }

    safeDefine(Navigator.prototype, 'platform', { get: () => profile.platform, configurable: true });
    safeDefine(Navigator.prototype, 'vendor', { get: () => profile.vendor, configurable: true });
    safeDefine(Navigator.prototype, 'maxTouchPoints', { get: () => profile.maxTouchPoints, configurable: true });
    safeDefine(Navigator.prototype, 'hardwareConcurrency', { get: () => profile.hardwareConcurrency, configurable: true });
    safeDefine(Navigator.prototype, 'deviceMemory', { get: () => profile.deviceMemory, configurable: true });

    const blockedPeerConnection = function() {
        throw new DOMException('WebRTC disabled by privacy profile', 'NotAllowedError');
    };
    ['RTCPeerConnection', 'webkitRTCPeerConnection', 'mozRTCPeerConnection'].forEach((key) => {
        safeDefine(window, key, { value: blockedPeerConnection, configurable: true, writable: true });
    });
    if (navigator.mediaDevices) {
        safeDefine(navigator.mediaDevices, 'getUserMedia', {
            value: function() { return Promise.reject(new DOMException('Permission denied', 'NotAllowedError')); },
            configurable: true
        });
        safeDefine(navigator.mediaDevices, 'enumerateDevices', {
            value: function() { return Promise.resolve([]); },
            configurable: true
        });
    }
})();
""".replace(
        "__BROWSERSCAN_PROFILE__",
        json.dumps(
            {
                "platform": platform,
                "vendor": vendor,
                "maxTouchPoints": max_touch_points,
                "hardwareConcurrency": hardware_concurrency,
                "deviceMemory": device_memory,
            },
            ensure_ascii=False,
        ),
    )


def _safe_int(value, default=0):
    try:
        return int(float(value))
    except Exception:
        return default


def _stable_seed_int(seed_value):
    raw = str(seed_value or "kun-default-seed").encode("utf-8", "ignore")
    return int(hashlib.sha256(raw).hexdigest()[:16], 16)


def _pick(rng, values):
    return values[rng.randrange(0, len(values))]


def _stable_rgb_noise(rng, magnitude=2):
    """返回稳定但至少一个 RGB 通道非 0 的读出扰动。"""
    noise = [
        rng.randint(-magnitude, magnitude),
        rng.randint(-magnitude, magnitude),
        rng.randint(-magnitude, magnitude),
        0,
    ]
    if noise[0] == 0 and noise[1] == 0 and noise[2] == 0:
        noise[rng.randrange(0, 3)] = 1
    return noise


def build_fingerprint_profile(device, seed=None):
    """根据设备信息生成一组自洽的浏览器指纹。seed 相同则指纹稳定。"""
    device = device or {}
    # UA 是设备/模式环境的一部分，必须完整使用设备配置里的原始 UA。
    # QQ/微信/浏览器模式的差异通过后续 JS 环境模拟补齐，不在这里按域名或规则改写 UA。
    ua = str(device.get("userAgent", ""))
    width = _safe_int(device.get("width"), 390)
    height = _safe_int(device.get("height"), 844)
    try:
        pixel_ratio = float(device.get("pixelRatio", 3) or 3)
    except Exception:
        pixel_ratio = 3
    renderer = str(device.get("renderer", ""))
    platform_value = str(device.get("platform", ""))
    seed_value = (
        seed
        or device.get("fingerprintSeed")
        or device.get("seed")
        or os.environ.get("KUNKUN_FINGERPRINT_SEED")
        or f"{ua}|{width}x{height}|{pixel_ratio}|{renderer}"
    )
    rng = pyrandom.Random(_stable_seed_int(seed_value))

    is_ios = "iPhone" in ua or "iPad" in ua or platform_value in ("iPhone", "iPad")
    is_android = "Android" in ua or (not is_ios and "Linux" in platform_value)
    is_mobile = is_ios or is_android or "Mobile" in ua

    if is_ios:
        nav_platform = "iPhone" if "iPad" not in ua else "iPad"
        vendor = "Apple Computer, Inc."
        webgl_vendor = "Apple Inc."
        webgl_renderer = renderer or "Apple GPU"
        hardware = _pick(rng, [4, 6])
        memory = _pick(rng, [4, 8])
        max_touch = 5
        ua_platform = "iOS"
        model = "iPhone"
        max_texture = 16384
    elif is_android:
        nav_platform = platform_value or (
            "Linux aarch64"
            if ("aarch64" in ua or "arm64" in ua or "Android 1" in ua)
            else "Linux armv8l"
        )
        vendor = "Google Inc."
        webgl_vendor = "Qualcomm" if ("Adreno" in renderer or not renderer) else "ARM"
        webgl_renderer = renderer or _pick(
            rng, ["Adreno (TM) 640", "Adreno (TM) 650", "Mali-G78"]
        )
        hardware = _pick(rng, [6, 8])
        # Chromium navigator.deviceMemory 只暴露 2 的幂/固定档位；6GB 会被 BrowserScan
        # 判为“Incorrect RAM information”，因此只使用真实 Chromium 常见可见档位。
        memory = _pick(rng, [4, 8])
        max_touch = 5
        ua_platform = "Android"
        model = _pick(rng, ["Pixel 6", "Pixel 7", "M2102K1C", "VOG-AL00"])
        max_texture = 8192
    else:
        nav_platform = platform_value or "Win32"
        vendor = "Google Inc."
        webgl_vendor = str(device.get("vendor") or "Google Inc.")
        webgl_renderer = (
            renderer
            or "ANGLE (Intel, Intel(R) UHD Graphics Direct3D11 vs_5_0 ps_5_0, D3D11)"
        )
        hardware = _pick(rng, [4, 8, 12])
        memory = _pick(rng, [4, 8, 16])
        max_touch = 0
        ua_platform = "Windows"
        model = ""
        max_texture = 16384

    chrome_major = "130"
    if "Chrome/" in ua:
        try:
            chrome_major = ua.split("Chrome/", 1)[1].split(".", 1)[0]
        except Exception:
            pass

    def _ua_token_version(token, default=""):
        if token not in ua:
            return default
        try:
            return ua.split(token, 1)[1].split(" ", 1)[0].strip()
        except Exception:
            return default

    def _extract_soul_version(u):
        m = re.search(r"SoulApp/([0-9.]+)", u) or re.search(r"SoulBegin-iOS-([0-9.]+)", u)
        return m.group(1) if m else "6.38.0"

    def _extract_soul_net_type(u):
        m = re.search(r"SoulBegin-iOS-[0-9.]+-([A-Za-z0-9]+)-SoulEnd", u)
        return m.group(1) if m else "WIFI"

    is_soul_mode = "SoulApp/" in ua or "SoulBegin" in ua or "SoulEnd" in ua
    is_qq_mode = not is_soul_mode and ("QQ/" in ua or "MQQBrowser" in ua or "V1_AND_SQ" in ua)
    is_wechat_mode = not is_soul_mode and ("MicroMessenger/" in ua or "WeChat/" in ua)
    browser_mode = "soul" if is_soul_mode else ("wechat" if is_wechat_mode else ("qq" if is_qq_mode else "browser"))

    return {
        "seed": str(seed_value),
        "seedInt": _stable_seed_int(seed_value) & 0x7FFFFFFF,
        "userAgent": ua,
        "appVersion": ua.replace("Mozilla/", "", 1)
        if ua.startswith("Mozilla/")
        else ua,
        "platform": nav_platform,
        "vendor": vendor,
        "language": "zh-CN",
        "languages": ["zh-CN", "zh", "en-US", "en"],
        "hardwareConcurrency": hardware,
        "deviceMemory": memory,
        "maxTouchPoints": max_touch,
        "productSub": "20030107",
        "screen": {
            "width": width,
            "height": height,
            "availWidth": width,
            "availHeight": max(1, height - (0 if is_mobile else 40)),
            "colorDepth": 24,
            "pixelDepth": 24,
            "devicePixelRatio": pixel_ratio,
        },
        "timezone": "Asia/Shanghai",
        "isMobile": is_mobile,
        "hasTouch": max_touch > 0,
        "webglVendor": webgl_vendor,
        "webglRenderer": webgl_renderer,
        "webglVersion": "WebGL 1.0 (OpenGL ES 2.0 Chromium)"
        if is_android
        else ("WebGL 1.0" if is_ios else "WebGL 1.0 (OpenGL ES 2.0 Chromium)"),
        "glslVersion": "WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)",
        "maxTextureSize": max_texture,
        "webglParameters": {
            "maxRenderbufferSize": max_texture,
            "maxViewportDims": [max_texture, max_texture],
            "aliasedPointSizeRange": [1, 1024 if is_mobile else 2048],
            "aliasedLineWidthRange": [1, 1],
            "redBits": 8,
            "greenBits": 8,
            "blueBits": 8,
            "alphaBits": 8,
            "depthBits": 24,
            "stencilBits": 8,
            "maxVertexUniformVectors": 1024 if is_mobile else 4096,
            "maxVaryingVectors": 30 if is_mobile else 31,
            "maxFragmentUniformVectors": 1024 if is_mobile else 4096,
            "maxTextureImageUnits": 16,
            "maxVertexTextureImageUnits": 16,
            "maxCombinedTextureImageUnits": 32,
        },
        # CanvasBlocker parameterChangeDefinition 风格的稳定 WebGL 参数表。
        # BrowserScan 会枚举大量 getParameter limits，不能只改 vendor/renderer。
        "webglParameterTable": {
            "2928": [0, 1],  # DEPTH_RANGE
            "32883": 2048 if is_mobile else 8192,
            "33000": 1_000_000 if is_mobile else 10_000_000,
            "33001": 1_000_000 if is_mobile else 10_000_000,
            "3379": max_texture,
            "3386": [max_texture, max_texture],
            "33901": [1, 1024 if is_mobile else 2048],
            "33902": [1, 1],
            "34024": max_texture,
            "34045": 2,
            "34076": max_texture,
            "3410": 8,
            "3411": 8,
            "3412": 8,
            "3413": 8,
            "3414": 24,
            "3415": 8,
            "34921": 16 if is_mobile else 32,
            "34930": 16,
            "35071": 2048,
            "35371": 12 if is_mobile else 14,
            "35373": 12 if is_mobile else 14,
            "35374": 24 if is_mobile else 28,
            "35375": 24 if is_mobile else 36,
            "35376": 16384 if is_mobile else 65536,
            "35377": 49152 if is_mobile else 229376,
            "35379": 49152 if is_mobile else 229376,
            "35657": 1024 if is_mobile else 4096,
            "35658": 1024 if is_mobile else 4096,
            "35659": 60 if is_mobile else 124,
            "35660": 16,
            "35661": 32 if is_mobile else 48,
            "35968": 4,
            "35978": 64,
            "36203": 4_294_967_295,
            "36347": 1024 if is_mobile else 4096,
            "36348": 30 if is_mobile else 31,
            "36349": 1024 if is_mobile else 4096,
            "37154": 64 if is_mobile else 128,
            "37157": 64 if is_mobile else 128,
        },
        "webglSupportedExtensions": [
            "ANGLE_instanced_arrays",
            "EXT_blend_minmax",
            "EXT_color_buffer_half_float",
            "EXT_disjoint_timer_query",
            "EXT_float_blend",
            "EXT_frag_depth",
            "EXT_shader_texture_lod",
            "EXT_texture_compression_bptc",
            "EXT_texture_compression_rgtc",
            "EXT_texture_filter_anisotropic",
            "KHR_parallel_shader_compile",
            "OES_element_index_uint",
            "OES_fbo_render_mipmap",
            "OES_standard_derivatives",
            "OES_texture_float",
            "OES_texture_float_linear",
            "OES_texture_half_float",
            "OES_texture_half_float_linear",
            "OES_vertex_array_object",
            "WEBGL_color_buffer_float",
            "WEBGL_compressed_texture_astc",
            "WEBGL_compressed_texture_etc",
            "WEBGL_compressed_texture_etc1",
            "WEBGL_debug_renderer_info",
            "WEBGL_debug_shaders",
            "WEBGL_depth_texture",
            "WEBGL_draw_buffers",
            "WEBGL_lose_context",
        ]
        if is_android
        else None,
        "connection": {
            "type": "cellular" if is_android else "wifi",
            "effectiveType": _pick(rng, ["4g", "5g"]) if is_android else "4g",
            "rtt": _pick(rng, [40, 60, 80]),
            "downlink": _pick(rng, [7.8, 10, 13.2]),
            "saveData": False,
        },
        "uaData": {
            "mobile": is_mobile,
            "platform": ua_platform,
            "model": model,
            "brands": [
                {"brand": "Chromium", "version": chrome_major},
                {"brand": "Google Chrome", "version": chrome_major},
                {"brand": "Not=A?Brand", "version": "99"},
            ],
            "fullVersionList": [
                {"brand": "Chromium", "version": f"{chrome_major}.0.0.0"},
                {"brand": "Google Chrome", "version": f"{chrome_major}.0.0.0"},
                {"brand": "Not=A?Brand", "version": "99.0.0.0"},
            ],
        },
        "runtimeMode": browser_mode,
        "qqRuntime": {
            "enabled": is_qq_mode,
            "qqVersion": _ua_token_version("QQ/", "9.1.35"),
            "mqqBrowserVersion": _ua_token_version("MQQBrowser/", "6.2"),
            "tbsVersion": _ua_token_version("TBS/", "047001"),
        },
        "wechatRuntime": {
            "enabled": is_wechat_mode,
            "wechatVersion": _ua_token_version("MicroMessenger/", "8.0.50"),
        },
        "soulRuntime": {
            "enabled": is_soul_mode,
            "soulVersion": _extract_soul_version(ua),
            "isIos": "SoulBegin-iOS" in ua or "iPhone" in ua,
            "netType": _extract_soul_net_type(ua),
            "deviceModel": model if is_android else "iPhone",
            "deviceVendor": "Apple" if is_ios else ("Google" if "Pixel" in model else ("Xiaomi" if any(x in model for x in ("23", "24", "M2")) else "Qualcomm")),
            "deviceId": "".join(rng.choice("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_") for _ in range(24)),
            "trackId": "".join(rng.choice("0123456789abcdef") for _ in range(16)) + str(int(time.time() * 1000)),
        },
        "canvasNoise": _stable_rgb_noise(rng, 2),
        "webglPixelNoise": _stable_rgb_noise(rng, 1),
        "audioNoise": rng.uniform(-0.00000003, 0.00000003),
        "audioFixedIndex": rng.randint(0, 29),
        "geometryNoise": rng.uniform(-0.004, 0.004),
        "navigatorExtras": {
            "appCodeName": "Mozilla",
            "appName": "Netscape",
            "buildID": "20181001000000" if is_ios else "",
            "oscpu": "Linux aarch64"
            if is_android
            else ("Intel Mac OS X" if is_ios else "Windows NT 10.0"),
            "product": "Gecko",
            "vendorSub": "",
        },
    }


def fingerprint_spoof_js(device, seed=None):
    profile_json = json.dumps(
        build_fingerprint_profile(device, seed), ensure_ascii=False
    )
    js = r"""
(() => {
    const fp = __FP_PROFILE__;
    const safeDefine = (obj, prop, descriptor) => { try { Object.defineProperty(obj, prop, descriptor); } catch (e) {} };
    const safeDelete = (obj, prop) => { try { delete obj[prop]; } catch (e) {} };
    const nativeSourceMap = new WeakMap();
    const rawFunctionToString = Function.prototype.toString;
    const markNative = (fn, name, isGetter) => {
        try {
            const prefix = isGetter ? `function get ${name || fn.name || ''}` : `function ${name || fn.name || ''}`;
            const nativeStr = `${prefix}() { [native code] }`;
            nativeSourceMap.set(fn, nativeStr);
            safeDefine(fn, 'toString', { value: function toString() { return nativeSourceMap.get(fn) || nativeStr; }, configurable: true });
        } catch (e) {}
        return fn;
    };
    try {
        const proxyToString = new Proxy(rawFunctionToString, {
            apply(target, thisArg, args) {
                if (nativeSourceMap.has(thisArg)) return nativeSourceMap.get(thisArg);
                return Reflect.apply(target, thisArg, args);
            }
        });
        nativeSourceMap.set(proxyToString, 'function toString() { [native code] }');
        safeDefine(Function.prototype, 'toString', {
            value: proxyToString,
            configurable: true,
            writable: true
        });
    } catch (e) {}

    if (window.__kun_fingerprint_spoof_installed__) return;
    Object.defineProperty(window, '__kun_fingerprint_spoof_installed__', { value: true, configurable: false });

    const visibleUserAgent = fp.userAgent;
    const visibleAppVersion = visibleUserAgent.startsWith('Mozilla/') ? visibleUserAgent.replace('Mozilla/', '', 1) : visibleUserAgent;
    const isSafariLike = /iPhone|iPad|iPod/i.test(visibleUserAgent) || (/Safari/i.test(visibleUserAgent) && !/Chrome|Chromium|CriOS|FxiOS|Edg|OPR/i.test(visibleUserAgent));
    const shouldExposeChromium = !fp.isMobile && !isSafariLike && /Chrome|Chromium|CriOS|Edg|OPR/i.test(visibleUserAgent);
    const navProps = Object.assign({ userAgent: visibleUserAgent, appVersion: visibleAppVersion, platform: fp.platform, vendor: fp.vendor, language: fp.language, languages: Object.freeze(fp.languages.slice()), hardwareConcurrency: fp.hardwareConcurrency, deviceMemory: fp.deviceMemory, maxTouchPoints: fp.maxTouchPoints, productSub: fp.productSub, webdriver: undefined }, fp.navigatorExtras || {});
    if (isSafariLike) delete navProps.deviceMemory;
    if (shouldExposeChromium) {
        delete navProps.buildID;
        delete navProps.oscpu;
        ['buildID', 'oscpu', 'mozConnection', 'mozGetUserMedia'].forEach((key) => { safeDelete(Navigator.prototype, key); safeDelete(navigator, key); });
    }
    safeDelete(navigator, 'webdriver');
    safeDelete(Navigator.prototype, 'webdriver');
    Object.keys(navProps).forEach((key) => {
        if (key === 'webdriver') return;
        const getter = markNative(function navigatorGetter() { return navProps[key]; }, key, true);
        safeDefine(Navigator.prototype, key, { get: getter, configurable: true });
        // Firefox 等内核的实例层可能存在只读 own descriptor；只写 prototype 会被 own value 遮蔽，
        // 导致微信落地页仍看到 maxTouchPoints=0/platform=MacIntel 等宿主环境。
        safeDelete(navigator, key);
        safeDefine(navigator, key, { get: markNative(function navigatorOwnGetter() { return navProps[key]; }, key, true), configurable: true });
    });

    // 不再强行重写 userAgentData：BrowserScan 会对比请求头里的 sec-ch-ua 和
    // JS 侧 navigator.userAgentData。Playwright/真实 Chrome 的 sec-ch-ua 仍来自
    // 内核版本，单独 JS 改写会触发 “UserAgent is different”。缺失时也不补，
    // 让 Firefox/Safari 保持原生缺失状态。
    // 「删还是留」由 wechatRulnAsync 按 UA 家族决定（should_strip_user_agent_data：
    // Safari/iOS 家族删、Chrome 家族保留），见计划书 §4.5 缺陷 A。

    const createBridgeEventApi = () => {
        const listeners = Object.create(null);
        const add = (name, callback) => {
            if (typeof callback !== 'function') return;
            (listeners[name] || (listeners[name] = [])).push(callback);
        };
        const remove = (name, callback) => {
            if (!listeners[name]) return;
            if (!callback) { listeners[name] = []; return; }
            listeners[name] = listeners[name].filter((fn) => fn !== callback);
        };
        const emit = (name, payload) => {
            (listeners[name] || []).slice().forEach((fn) => { try { fn(payload || {}); } catch (e) {} });
        };
        return { add, remove, emit };
    };
    const makeInAppBridge = (bridgeName) => {
        const events = createBridgeEventApi();
        return {
            invoke: markNative(function(method, params, callback) {
                const response = { err_msg: `${method || 'invoke'}:ok` };
                if (typeof callback === 'function') setTimeout(() => callback(response), 0);
                return response;
            }, 'invoke'),
            call: markNative(function(method, params, callback) {
                const response = { ret: 0, result: 'ok', err_msg: `${method || 'call'}:ok` };
                if (typeof callback === 'function') setTimeout(() => callback(response), 0);
                return response;
            }, 'call'),
            callHandler: markNative(function(method, params, callback) {
                const response = { ret: 0, result: 'ok', err_msg: `${method || 'callHandler'}:ok` };
                if (typeof callback === 'function') setTimeout(() => callback(response), 0);
                return response;
            }, 'callHandler'),
            on: markNative((name, callback) => events.add(name, callback), 'on'),
            off: markNative((name, callback) => events.remove(name, callback), 'off'),
            publish: markNative((name, payload) => events.emit(name, payload), 'publish'),
            subscribe: markNative((name, callback) => events.add(name, callback), 'subscribe'),
            emit: markNative((name, payload) => events.emit(name, payload), 'emit'),
            _name: bridgeName
        };
    };
    const exposeChromeRuntimeShell = () => {
        if (!shouldExposeChromium) return;
        const chromeObject = window.chrome && typeof window.chrome === 'object' ? window.chrome : {};
        const app = chromeObject.app && typeof chromeObject.app === 'object' ? chromeObject.app : {};
        safeDefine(app, 'isInstalled', { value: false, configurable: true });
        safeDefine(app, 'InstallState', { value: Object.freeze({ DISABLED: 'disabled', INSTALLED: 'installed', NOT_INSTALLED: 'not_installed' }), configurable: true });
        safeDefine(app, 'RunningState', { value: Object.freeze({ CANNOT_RUN: 'cannot_run', READY_TO_RUN: 'ready_to_run', RUNNING: 'running' }), configurable: true });
        safeDefine(chromeObject, 'app', { value: app, configurable: true });
        // 普通移动网页不处在扩展上下文；从空对象硬造 chrome.runtime 会被对方标记 chrome_fake。
        // 只在宿主原本存在 runtime 时做最小 native-mask，不主动补 connect/sendMessage。
        if (chromeObject.runtime && typeof chromeObject.runtime === 'object') {
            safeDefine(chromeObject.runtime, 'id', { value: undefined, configurable: true });
            if (typeof chromeObject.runtime.connect === 'function') markNative(chromeObject.runtime.connect, 'connect');
            if (typeof chromeObject.runtime.sendMessage === 'function') markNative(chromeObject.runtime.sendMessage, 'sendMessage');
        }
        safeDefine(chromeObject, 'csi', { value: markNative(function csi() { return { onloadT: Date.now(), startE: Date.now(), pageT: 0, tran: 15 }; }, 'csi'), configurable: true });
        safeDefine(chromeObject, 'loadTimes', { value: markNative(function loadTimes() { return { requestTime: Date.now() / 1000, startLoadTime: Date.now() / 1000, commitLoadTime: Date.now() / 1000, finishDocumentLoadTime: Date.now() / 1000, finishLoadTime: Date.now() / 1000, firstPaintTime: 0, firstPaintAfterLoadTime: 0, navigationType: 'Other', wasFetchedViaSpdy: false, wasNpnNegotiated: false, npnNegotiatedProtocol: 'unknown', wasAlternateProtocolAvailable: false, connectionInfo: 'unknown' }; }, 'loadTimes'), configurable: true });
        safeDefine(window, 'chrome', { value: chromeObject, configurable: true, writable: false });
    };
    const exposeWechatRuntime = () => {
        if (!fp.wechatRuntime || !fp.wechatRuntime.enabled) return;
        const weixin = window.WeixinJSBridge && typeof window.WeixinJSBridge === 'object' ? window.WeixinJSBridge : makeInAppBridge('WeixinJSBridge');
        safeDefine(window, 'WeixinJSBridge', { value: weixin, configurable: true, writable: true });
        const miniProgram = {
            navigateTo: markNative((opts) => { opts && typeof opts.success === 'function' && setTimeout(() => opts.success({ errMsg: 'navigateTo:ok' }), 0); }, 'navigateTo'),
            navigateBack: markNative((opts) => { opts && typeof opts.success === 'function' && setTimeout(() => opts.success({ errMsg: 'navigateBack:ok' }), 0); }, 'navigateBack'),
            postMessage: markNative(() => {}, 'postMessage'),
            getEnv: markNative((callback) => { if (typeof callback === 'function') setTimeout(() => callback({ miniprogram: false }), 0); }, 'getEnv')
        };
        const wx = window.wx && typeof window.wx === 'object' ? window.wx : {};
        safeDefine(wx, 'miniProgram', { value: miniProgram, configurable: true, writable: true });
        safeDefine(wx, 'ready', { value: markNative((callback) => { if (typeof callback === 'function') setTimeout(callback, 0); }, 'ready'), configurable: true, writable: true });
        safeDefine(wx, 'error', { value: markNative(() => {}, 'error'), configurable: true, writable: true });
        safeDefine(wx, 'config', { value: markNative(() => {}, 'config'), configurable: true, writable: true });
        safeDefine(wx, 'checkJsApi', { value: markNative((opts) => { if (opts && typeof opts.success === 'function') setTimeout(() => opts.success({ checkResult: {}, errMsg: 'checkJsApi:ok' }), 0); }, 'checkJsApi'), configurable: true, writable: true });
        safeDefine(window, 'wx', { value: wx, configurable: true, writable: true });
        safeDefine(window, '__wxjs_environment', { value: 'browser', configurable: true, writable: true });
        const fireWechatReady = () => {
            try { document.dispatchEvent(new Event('WeixinJSBridgeReady')); } catch (e) {}
            try { window.dispatchEvent(new Event('WeixinJSBridgeReady')); } catch (e) {}
        };
        [0, 50, 300, 1000].forEach((delay) => setTimeout(fireWechatReady, delay));

        // 移动端环境补全（指纹层）
        if (typeof window.orientation === 'undefined') {
            safeDefine(window, 'orientation', { value: 0, configurable: true, writable: true });
        }
        if (!('ontouchstart' in window)) {
            safeDefine(window, 'ontouchstart', { value: null, configurable: true, writable: true });
        }
        if (!navigator.connection) {
            const conn = { effectiveType: '4g', type: 'cellular', downlink: 10, rtt: 50, saveData: false, addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; } };
            try { Object.defineProperty(Navigator.prototype, 'connection', { get: () => conn, configurable: true }); } catch (e) { safeDefine(navigator, 'connection', { value: conn, configurable: true }); }
        }
        if (!navigator.getBattery) {
            safeDefine(Navigator.prototype, 'getBattery', { value: markNative(function() { return Promise.resolve({ charging: true, chargingTime: 0, dischargingTime: Infinity, level: 1, addEventListener() {}, removeEventListener() {} }); }, 'getBattery'), configurable: true });
        }
    };
    const exposeQQRuntime = () => {
        if (!fp.qqRuntime || !fp.qqRuntime.enabled) return;
        const qqBridge = window.QQJSBridge && typeof window.QQJSBridge === 'object' ? window.QQJSBridge : makeInAppBridge('QQJSBridge');
        const mqq = window.mqq && typeof window.mqq === 'object' ? window.mqq : makeInAppBridge('mqq');
        const qbrowser = window.qbrowser && typeof window.qbrowser === 'object' ? window.qbrowser : makeInAppBridge('qbrowser');
        const runtimeInfo = Object.freeze({ qqVersion: fp.qqRuntime.qqVersion || '', mqqBrowserVersion: fp.qqRuntime.mqqBrowserVersion || '', tbsVersion: fp.qqRuntime.tbsVersion || '' });
        Object.assign(mqq, {
            QQVersion: runtimeInfo.qqVersion,
            android: /Android/i.test(visibleUserAgent),
            iOS: /iPhone|iPad|iPod/i.test(visibleUserAgent),
            support: true,
            browser: runtimeInfo.mqqBrowserVersion,
            compare: markNative(() => 0, 'compare'),
            build: markNative(() => true, 'build'),
            invoke: mqq.invoke || qqBridge.invoke,
            invokeSchema: markNative(function(schema, callback) { if (typeof callback === 'function') setTimeout(() => callback({ ret: 0 }), 0); return true; }, 'invokeSchema')
        });
        safeDefine(mqq, 'QbizApi', { value: Object.assign(makeInAppBridge('QbizApi'), { getVersion: markNative(() => runtimeInfo.qqVersion, 'getVersion') }), configurable: true });
        safeDefine(qbrowser, 'version', { value: runtimeInfo.mqqBrowserVersion, configurable: true });
        safeDefine(qbrowser, 'platform', { value: /Android/i.test(visibleUserAgent) ? 'android' : 'ios', configurable: true });
        safeDefine(window, 'QQJSBridge', { value: qqBridge, configurable: true, writable: true });
        safeDefine(window, 'mqq', { value: mqq, configurable: true, writable: true });
        safeDefine(window, 'qbrowser', { value: qbrowser, configurable: true, writable: true });
        setTimeout(() => {
            try { document.dispatchEvent(new Event('QQJSBridgeReady')); } catch (e) {}
            try { window.dispatchEvent(new Event('QQJSBridgeReady')); } catch (e) {}
        }, 0);
    };
    const exposeSoulRuntime = () => {
        if (!fp.soulRuntime || !fp.soulRuntime.enabled) return;
        const soulInfo = fp.soulRuntime;
        safeDefine(window, '__OUTER_UA__', {
            value: visibleUserAgent,
            configurable: true,
            writable: true
        });
        safeDefine(window, '__ENTRY_FAN_DEVICE__', {
            value: {
                platform: 'soul',
                version: soulInfo.soulVersion || '6.38.0',
                isIos: soulInfo.isIos ? 1 : 0
            },
            configurable: true,
            writable: true
        });
        if (typeof window.SoulApp === 'undefined') {
            safeDefine(window, 'SoulApp', {
                value: {
                    version: soulInfo.soulVersion || '6.38.0',
                    isIos: !!soulInfo.isIos,
                },
                configurable: true,
                writable: true,
                enumerable: false
            });
        }

        // 真实 Soul Android JSBridge 与 原生对象注入
        if (!soulInfo.isIos) {
            if (typeof window.AEJSBridgeSync === 'undefined') {
                const aeSync = {
                    dispatchSync: markNative(function dispatchSync(name, params) {
                        if (name === 'action_base_canIUse') {
                            return JSON.stringify({ code: 0, msg: '', data: 'false' });
                        }
                        if (name === 'action_base_getEngineInfo') {
                            return JSON.stringify({ code: 0, msg: '', data: 'webkit' });
                        }
                        return '';
                    }, 'dispatchSync'),
                    handleJs: markNative(function handleJs(url) {}, 'handleJs')
                };
                safeDefine(window, 'AEJSBridgeSync', { value: aeSync, configurable: true, writable: true, enumerable: true });
            }
            if (typeof window.ANDROID_OBJECT_NAME === 'undefined') {
                const androidObj = {
                    sendError: markNative(function sendError(msg) {}, 'sendError'),
                    sendResource: markNative(function sendResource(msg) {}, 'sendResource')
                };
                safeDefine(window, 'ANDROID_OBJECT_NAME', { value: androidObj, configurable: true, writable: true, enumerable: true });
            }
            if (typeof window.nativeSoulPageTrackId === 'undefined') {
                safeDefine(window, 'nativeSoulPageTrackId', {
                    value: soulInfo.trackId || (((fp.seedInt >>> 0).toString(16).padStart(8, '0')).repeat(2) + Date.now()),
                    configurable: true,
                    writable: true,
                    enumerable: true
                });
            }
            if (typeof window.BrowserTiming === 'undefined') {
                const now = Date.now();
                safeDefine(window, 'BrowserTiming', {
                    value: {
                        initTime: now - 35,
                        startLoadTime: now - 20,
                        onStartedTime: now - 15,
                        networkType: soulInfo.netType || (fp.connection && fp.connection.type === 'wifi' ? 'WIFI' : '5G'),
                        isLowPowerMode: false,
                        pageType: 'fullscreen',
                        darkMode: 'dark',
                        deviceId: soulInfo.deviceId || 'atWSULKX9t0DAMuMspzLhIJg',
                        deviceVendor: soulInfo.deviceVendor || 'Google',
                        deviceModel: soulInfo.deviceModel || 'Pixel 9',
                        userIdEcpt: ''
                    },
                    configurable: true,
                    writable: true,
                    enumerable: true
                });
            }
            if (typeof window.AEJSBridge === 'undefined') {
                let untreatedDispatchMsgs = [];
                const eventCallbacks = {};
                const dispatchCallbacks = {};
                let uniqueId = 1;
                const aeBridge = {
                    addEventListener: markNative(function addEventListener(req) {
                        if (!req || !req.handlerName) return;
                        const exec = req.exec || req.callback;
                        if (!exec) return;
                        (eventCallbacks[req.handlerName] || (eventCallbacks[req.handlerName] = [])).push(exec);
                        if (req.callback) req.callback({ msg: 'add success ~', code: 0 });
                    }, 'addEventListener'),
                    removeEventListener: markNative(function removeEventListener(req) {
                        if (!req || !req.handlerName) return;
                        const exec = req.exec || req.callback;
                        const list = eventCallbacks[req.handlerName];
                        if (list && exec) {
                            const idx = list.indexOf(exec);
                            if (idx !== -1) list.splice(idx, 1);
                        }
                        if (req.callback) req.callback({ msg: 'delete success ~', code: 0 });
                    }, 'removeEventListener'),
                    dispatch: markNative(function dispatch(req) {
                        if (!req || !req.handlerName) return;
                        if (req.callback) {
                            const cbId = 'cb_' + (uniqueId++) + '_' + Date.now();
                            dispatchCallbacks[cbId] = req.callback;
                            req.callbackId = cbId;
                        }
                        untreatedDispatchMsgs.push(req);
                    }, 'dispatch'),
                    dispatchSync: markNative(function dispatchSync(req) {
                        if (!req || !req.handlerName) return;
                        try {
                            const res = window.AEJSBridgeSync ? window.AEJSBridgeSync.dispatchSync(req.handlerName, JSON.stringify(req.params)) : '';
                            return JSON.parse(res);
                        } catch (e) { return ''; }
                    }, 'dispatchSync'),
                    _fetchQueue: markNative(function _fetchQueue() {
                        const res = JSON.stringify(untreatedDispatchMsgs);
                        untreatedDispatchMsgs = [];
                        return res;
                    }, '_fetchQueue'),
                    _handleMessageFromNative: markNative(function _handleMessageFromNative(msgJson) {}, '_handleMessageFromNative')
                };
                safeDefine(window, 'AEJSBridge', { value: aeBridge, configurable: true, writable: true, enumerable: true });
            }
            if (typeof window.SoulEventCenter === 'undefined') {
                function SoulEventCenter() {
                    this.__events = {};
                    this.__initialized = true;
                }
                SoulEventCenter.prototype.on = markNative(function on(name, cb) {
                    (this.__events[name] || (this.__events[name] = [])).push(cb);
                }, 'on');
                SoulEventCenter.prototype.off = markNative(function off(name, cb) {
                    if (!name) { this.__events = {}; return; }
                    if (!cb) { delete this.__events[name]; return; }
                    const list = this.__events[name];
                    if (list) {
                        const idx = list.indexOf(cb);
                        if (idx !== -1) list.splice(idx, 1);
                    }
                }, 'off');
                SoulEventCenter.prototype.emit = markNative(function emit(name, data) {
                    const list = this.__events[name];
                    if (list) list.forEach((fn) => { try { fn(data); } catch (e) {} });
                }, 'emit');
                SoulEventCenter.prototype.contains = markNative(function contains(name) {
                    return !!this.__events[name];
                }, 'contains');
                safeDefine(window, 'SoulEventCenter', { value: new SoulEventCenter(), configurable: true, writable: true, enumerable: true });
            }
            try {
                const readyEvt = document.createEvent('Events');
                readyEvt.initEvent('AEJSBridgeReady', false, false);
                readyEvt.bridge = window.AEJSBridge;
                document.dispatchEvent(readyEvt);
                window.dispatchEvent(readyEvt);
            } catch (e) {}
            try {
                if (document.documentElement && !document.querySelector('iframe[data-soul-bridge]')) {
                    const bif = document.createElement('iframe');
                    bif.style.display = 'none';
                    bif.setAttribute('data-soul-bridge', 'true');
                    document.documentElement.appendChild(bif);
                }
            } catch (e) {}
        }

        // 移动端环境补全（指纹层）
        if (typeof window.orientation === 'undefined') {
            safeDefine(window, 'orientation', { value: 0, configurable: true, writable: true });
        }
        if (!('ontouchstart' in window)) {
            safeDefine(window, 'ontouchstart', { value: null, configurable: true, writable: true });
        }

        // 响应 iframe postMessage 握手 (适配 17m.my / u4n8zpe.hdcbip.com 请求)
        window.addEventListener('message', function(event) {
            try {
                const data = event.data;
                if (!data || typeof data !== 'object') return;
                if (data.type === 'requestOuterUA') {
                    if (event.source && typeof event.source.postMessage === 'function') {
                        event.source.postMessage({
                            type: 'outerUserAgent',
                            ua: visibleUserAgent
                        }, '*');
                    }
                } else if (data.type === 'requestTraceContext') {
                    if (event.source && typeof event.source.postMessage === 'function') {
                        event.source.postMessage({
                            type: 'traceContext',
                            traceId: 'soul-' + Date.now().toString(36),
                            token: '',
                            fanDevice: { platform: 'soul', version: soulInfo.soulVersion }
                        }, '*');
                    }
                }
            } catch (e) {}
        });
    };
    exposeChromeRuntimeShell();
    exposeWechatRuntime();
    exposeQQRuntime();
    exposeSoulRuntime();

    Object.keys(fp.screen).forEach((key) => {
        if (key === 'devicePixelRatio') return;
        safeDefine(Screen.prototype, key, { get: markNative(function screenGetter() { return fp.screen[key]; }, key, true), configurable: true });
        safeDefine(screen, key, { get: markNative(function screenOwnGetter() { return fp.screen[key]; }, key, true), configurable: true });
    });
    safeDefine(window, 'devicePixelRatio', { get: markNative(function devicePixelRatio() { return fp.screen.devicePixelRatio; }, 'devicePixelRatio', true), configurable: true });
    if (fp.hasTouch) safeDefine(window, 'ontouchstart', { value: null, writable: true, configurable: true });
    const isPortraitOrientation = Number(fp.screen.width || 0) <= Number(fp.screen.height || 0);
    const orientationType = isPortraitOrientation ? 'portrait-primary' : 'landscape-primary';
    const orientationAngle = isPortraitOrientation ? 0 : 90;
    const fakeScreenOrientation = (typeof ScreenOrientation !== 'undefined' && ScreenOrientation.prototype) ? Object.create(ScreenOrientation.prototype) : {};
    safeDefine(fakeScreenOrientation, 'type', { get: markNative(function type() { return orientationType; }, 'type', true), configurable: true, enumerable: true });
    safeDefine(fakeScreenOrientation, 'angle', { get: markNative(function angle() { return orientationAngle; }, 'angle', true), configurable: true, enumerable: true });
    safeDefine(fakeScreenOrientation, 'onchange', { value: null, writable: true, configurable: true });
    ['addEventListener', 'removeEventListener', 'dispatchEvent'].forEach((name) => {
        if (typeof EventTarget !== 'undefined' && EventTarget.prototype && typeof EventTarget.prototype[name] === 'function') {
            safeDefine(fakeScreenOrientation, name, { value: markNative(function eventTargetForwarder() { return EventTarget.prototype[name].apply(window, arguments); }, name), configurable: true });
        }
    });
    safeDefine(Screen.prototype, 'orientation', { get: markNative(function orientation() { return fakeScreenOrientation; }, 'orientation', true), configurable: true });
    safeDefine(screen, 'orientation', { get: markNative(function orientation() { return fakeScreenOrientation; }, 'orientation', true), configurable: true });
    safeDefine(window, 'orientation', { value: orientationAngle, configurable: true, writable: true });

    const createEmptyArrayLike = (prototypeName) => {
        const Proto = window[prototypeName] && window[prototypeName].prototype;
        const obj = Proto ? Object.create(Proto) : {};
        safeDefine(obj, 'length', { get: markNative(function length() { return 0; }, 'length', true), configurable: true, enumerable: false });
        safeDefine(obj, 'item', { value: markNative(function item() { return null; }, 'item'), configurable: true });
        safeDefine(obj, 'namedItem', { value: markNative(function namedItem() { return null; }, 'namedItem'), configurable: true });
        if (prototypeName === 'PluginArray') safeDefine(obj, 'refresh', { value: markNative(function refresh() {}, 'refresh'), configurable: true });
        return obj;
    };
    if (fp.isMobile) {
        const emptyPluginArray = createEmptyArrayLike('PluginArray');
        const emptyMimeTypeArray = createEmptyArrayLike('MimeTypeArray');
        safeDelete(navigator, 'plugins');
        safeDelete(navigator, 'mimeTypes');
        safeDefine(Navigator.prototype, 'plugins', { get: markNative(function plugins() { return emptyPluginArray; }, 'plugins', true), configurable: true });
        safeDefine(navigator, 'plugins', { get: markNative(function plugins() { return emptyPluginArray; }, 'plugins', true), configurable: true });
        safeDefine(Navigator.prototype, 'mimeTypes', { get: markNative(function mimeTypes() { return emptyMimeTypeArray; }, 'mimeTypes', true), configurable: true });
        safeDefine(navigator, 'mimeTypes', { get: markNative(function mimeTypes() { return emptyMimeTypeArray; }, 'mimeTypes', true), configurable: true });
    }

    try { const rawResolvedOptions = Intl.DateTimeFormat.prototype.resolvedOptions; safeDefine(Intl.DateTimeFormat.prototype, 'resolvedOptions', { value: markNative(function() { const opts = rawResolvedOptions.apply(this, arguments); opts.locale = fp.language; opts.timeZone = fp.timezone; return opts; }, 'resolvedOptions'), configurable: true }); } catch (e) {}
    try { const rawNumberResolvedOptions = Intl.NumberFormat.prototype.resolvedOptions; safeDefine(Intl.NumberFormat.prototype, 'resolvedOptions', { value: markNative(function() { const opts = rawNumberResolvedOptions.apply(this, arguments); opts.locale = fp.language; return opts; }, 'resolvedOptions'), configurable: true }); } catch (e) {}
    try { const rawCollatorResolvedOptions = Intl.Collator.prototype.resolvedOptions; safeDefine(Intl.Collator.prototype, 'resolvedOptions', { value: markNative(function() { const opts = rawCollatorResolvedOptions.apply(this, arguments); opts.locale = fp.language; return opts; }, 'resolvedOptions'), configurable: true }); } catch (e) {}
    try {
        const targetOffset = (fp.timezone === 'Asia/Shanghai' || fp.timezone === 'PRC') ? -480 : new Date().getTimezoneOffset();
        safeDefine(Date.prototype, 'getTimezoneOffset', {
            value: markNative(function getTimezoneOffset() { return targetOffset; }, 'getTimezoneOffset'),
            configurable: true,
            writable: true
        });
    } catch (e) {}

    const connection = { type: fp.connection.type || 'cellular', effectiveType: fp.connection.effectiveType, rtt: fp.connection.rtt, downlink: fp.connection.downlink, saveData: fp.connection.saveData, onchange: null, addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; } };
    const connectionKeys = shouldExposeChromium ? ['connection'] : ['connection', 'mozConnection', 'webkitConnection'];
    connectionKeys.forEach((key) => { safeDefine(Navigator.prototype, key, { get: () => connection, configurable: true }); safeDefine(navigator, key, { get: () => connection, configurable: true }); });

    // 保留原生 RTCPeerConnection，避免 visit.*.cn / Agora 客服落地页在初始化阶段因
    // WebRTC 构造器抛错而卡在空白 iframe。IP 隐私通过浏览器 launch/context 层控制；
    // 指纹注入层只删除与 visible Chromium UA 冲突的 Firefox moz* 泄漏。
    if (shouldExposeChromium) safeDelete(window, 'mozRTCPeerConnection');

    const defineNavigatorFunction = (prop, fn) => {
        try { safeDelete(navigator, prop); } catch (e) {}
        safeDefine(Navigator.prototype, prop, { value: fn, configurable: true, writable: true });
        safeDefine(navigator, prop, { value: fn, configurable: true, writable: true });
        try {
            if (typeof navigator[prop] !== 'function') {
                safeDefine(navigator, prop, { get: () => fn, configurable: true });
            }
        } catch (e) {}
    };

    if ((fp.wechatRuntime && fp.wechatRuntime.enabled) || (fp.soulRuntime && fp.soulRuntime.enabled)) {
        const batteryManager = Object.freeze({ charging: true, chargingTime: 0, dischargingTime: Infinity, level: 1, addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; } });
        defineNavigatorFunction('getBattery', markNative(function() { return Promise.resolve(batteryManager); }, 'getBattery'));
        if (!navigator.vibrate) {
            defineNavigatorFunction('vibrate', markNative(function() { return true; }, 'vibrate'));
        }
        if (!navigator.share) {
            defineNavigatorFunction('share', markNative(function() { return Promise.resolve(); }, 'share'));
        }
        safeDefine(document, 'hidden', { get: () => false, configurable: true });
        safeDefine(document, 'visibilityState', { get: () => 'visible', configurable: true });
        safeDefine(document, 'hasFocus', { value: markNative(function() { return true; }, 'hasFocus'), configurable: true });
    }

    if (navigator.permissions && navigator.permissions.query) { const rawQuery = navigator.permissions.query.bind(navigator.permissions); safeDefine(navigator.permissions, 'query', { value: markNative((params) => { const name = params && params.name; if (['camera', 'microphone', 'geolocation', 'midi', 'clipboard-read', 'clipboard-write', 'notifications'].includes(name)) return Promise.resolve({ state: 'prompt', onchange: null }); return rawQuery(params); }, 'query'), configurable: true }); }

    const cloneArrayLike = (value) => {
        if (!value || typeof value.length !== 'number') return value;
        try {
            if (ArrayBuffer.isView(value)) return new value.constructor(Array.from(value));
            return Array.prototype.slice.call(value);
        } catch (e) { return value; }
    };

    // CanvasBlocker-style WebGL: cover parameter table, debug extension, and readPixels readout.
    const webglParameterTable = fp.webglParameterTable || {};
    const getSpoofedWebglParameter = (parameter, rawGetParameter, context, args) => {
        if (parameter === 7936 || parameter === 37445) return fp.webglVendor;
        if (parameter === 7937 || parameter === 37446) return fp.webglRenderer;
        if (parameter === 7938) return fp.webglVersion;
        if (parameter === 35724) return fp.glslVersion;
        const key = String(parameter);
        if (Object.prototype.hasOwnProperty.call(webglParameterTable, key)) {
            const value = webglParameterTable[key];
            return Array.isArray(value) ? value.slice() : value;
        }
        return rawGetParameter.apply(context, args);
    };
    const applyStableWebglPixelNoise = (pixels) => {
        try {
            if (!pixels || !pixels.length) return pixels;
            const n = fp.webglPixelNoise || fp.canvasNoise || [0, 0, 0, 0];
            const seed = Number(fp.seedInt || 1) || 1;
            const limit = Math.min(pixels.length - 3, 1024);
            for (let i = 0; i < limit; i += 4) {
                const k = (seed + i * 1103515245) >>> 0;
                const touch = (i < 64) || ((k & 7) === 0);
                if (!touch) continue;
                const r = n[0] || (((k >>> 3) % 3) - 1);
                const g = n[1] || (((k >>> 5) % 3) - 1);
                const b = n[2] || (((k >>> 7) % 3) - 1);
                pixels[i] = Math.max(0, Math.min(255, pixels[i] + r));
                pixels[i + 1] = Math.max(0, Math.min(255, pixels[i + 1] + g));
                pixels[i + 2] = Math.max(0, Math.min(255, pixels[i + 2] + b));
            }
        } catch (e) {}
        return pixels;
    };
    const webglCanvasContexts = new WeakMap();
    const spoofWebGLContext = (Proto) => {
        if (!Proto || !Proto.getParameter) return;
        const rawGetParameter = Proto.getParameter;
        const rawGetExtension = Proto.getExtension;
        const rawGetSupportedExtensions = Proto.getSupportedExtensions;
        const rawGetContextAttributes = Proto.getContextAttributes;
        const rawReadPixels = Proto.readPixels;
        safeDefine(Proto, 'getParameter', {
            value: markNative(function(parameter) {
                const debugInfo = rawGetExtension ? rawGetExtension.call(this, 'WEBGL_debug_renderer_info') : null;
                if (debugInfo && parameter === debugInfo.UNMASKED_VENDOR_WEBGL) return fp.webglVendor;
                if (debugInfo && parameter === debugInfo.UNMASKED_RENDERER_WEBGL) return fp.webglRenderer;
                return getSpoofedWebglParameter(parameter, rawGetParameter, this, arguments);
            }, 'getParameter'),
            configurable: true
        });
        if (rawGetExtension) safeDefine(Proto, 'getExtension', {
            value: markNative(function(name) {
                const extension = rawGetExtension.apply(this, arguments);
                if (name === 'WEBGL_debug_renderer_info' && extension) {
                    try {
                        if (!extension.UNMASKED_VENDOR_WEBGL) safeDefine(extension, 'UNMASKED_VENDOR_WEBGL', { value: 37445, configurable: true });
                        if (!extension.UNMASKED_RENDERER_WEBGL) safeDefine(extension, 'UNMASKED_RENDERER_WEBGL', { value: 37446, configurable: true });
                    } catch (e) {}
                }
                return extension;
            }, 'getExtension'),
            configurable: true
        });
        if (rawGetSupportedExtensions && Array.isArray(fp.webglSupportedExtensions)) safeDefine(Proto, 'getSupportedExtensions', {
            value: markNative(function() {
                const raw = rawGetSupportedExtensions.apply(this, arguments) || [];
                const merged = fp.webglSupportedExtensions.filter((name) => raw.includes(name) || name === 'WEBGL_debug_renderer_info');
                raw.forEach((name) => { if (!merged.includes(name)) merged.push(name); });
                return merged;
            }, 'getSupportedExtensions'),
            configurable: true
        });
        if (rawGetContextAttributes) safeDefine(Proto, 'getContextAttributes', {
            value: markNative(function() {
                const attrs = rawGetContextAttributes.apply(this, arguments) || {};
                return Object.assign({}, attrs, { antialias: true, depth: true, stencil: false, alpha: true, premultipliedAlpha: true, preserveDrawingBuffer: false, powerPreference: 'default' });
            }, 'getContextAttributes'),
            configurable: true
        });
        if (rawReadPixels) safeDefine(Proto, 'readPixels', {
            value: markNative(function() {
                const result = rawReadPixels.apply(this, arguments);
                const pixels = arguments[6] || arguments[5];
                applyStableWebglPixelNoise(pixels);
                return result;
            }, 'readPixels'),
            configurable: true
        });
    };
    spoofWebGLContext(window.WebGLRenderingContext && WebGLRenderingContext.prototype);
    spoofWebGLContext(window.WebGL2RenderingContext && WebGL2RenderingContext.prototype);
    if (window.HTMLCanvasElement && HTMLCanvasElement.prototype.getContext) {
        const rawCanvasGetContext = HTMLCanvasElement.prototype.getContext;
        safeDefine(HTMLCanvasElement.prototype, 'getContext', {
            value: markNative(function(contextType) {
                const context = rawCanvasGetContext.apply(this, arguments);
                try {
                    const type = String(contextType || '').toLowerCase();
                    if (context && /^(webgl2?|experimental-webgl2?|moz-webgl)$/.test(type)) webglCanvasContexts.set(this, context);
                } catch (e) {}
                return context;
            }, 'getContext'),
            configurable: true,
            writable: true
        });
    }

    // CanvasBlocker-style canvas readout: clone/fake on output instead of permanently polluting source canvas.
    const noise = fp.canvasNoise;
    const mutateImageData = (imageData, selectedNoise) => {
        try {
            const data = imageData.data;
            const n = selectedNoise || noise || [1, 0, 0, 0];
            for (let i = 0; i < data.length; i += 64) {
                data[i] = Math.max(0, Math.min(255, data[i] + (n[0] || 0)));
                data[i + 1] = Math.max(0, Math.min(255, data[i + 1] + (n[1] || 0)));
                data[i + 2] = Math.max(0, Math.min(255, data[i + 2] + (n[2] || 0)));
            }
        } catch (e) {}
        return imageData;
    };
    const cloneCanvasWithStableNoise = (canvas) => {
        try {
            const clone = document.createElement('canvas');
            clone.width = canvas.width;
            clone.height = canvas.height;
            const ctx = clone.getContext('2d', { willReadFrequently: true });
            if (!ctx) return canvas;
            const gl = webglCanvasContexts.get(canvas);
            if (gl && gl.readPixels) {
                const width = Math.max(1, Math.min(canvas.width || gl.drawingBufferWidth || 1, gl.drawingBufferWidth || canvas.width || 1));
                const height = Math.max(1, Math.min(canvas.height || gl.drawingBufferHeight || 1, gl.drawingBufferHeight || canvas.height || 1));
                const pixels = new Uint8ClampedArray(width * height * 4);
                gl.readPixels(0, 0, width, height, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
                applyStableWebglPixelNoise(pixels);
                const imageData = new ImageData(pixels, width, height);
                ctx.putImageData(imageData, 0, 0);
            } else {
                ctx.drawImage(canvas, 0, 0);
            }
            const width = Math.max(1, Math.min(clone.width, 64));
            const height = Math.max(1, Math.min(clone.height, 64));
            const imageData = ctx.getImageData(0, 0, width, height);
            ctx.putImageData(mutateImageData(imageData, gl ? (fp.webglPixelNoise || noise) : noise), 0, 0);
            return clone;
        } catch (e) { return canvas; }
    };
    const cloneOffscreenWithStableNoise = (canvas) => {
        try {
            if (!window.OffscreenCanvas || !canvas || !canvas.getContext) return canvas;
            const clone = new OffscreenCanvas(canvas.width, canvas.height);
            const ctx = clone.getContext('2d', { willReadFrequently: true });
            if (!ctx) return canvas;
            ctx.drawImage(canvas, 0, 0);
            const width = Math.max(1, Math.min(clone.width, 64));
            const height = Math.max(1, Math.min(clone.height, 64));
            const imageData = ctx.getImageData(0, 0, width, height);
            ctx.putImageData(mutateImageData(imageData), 0, 0);
            return clone;
        } catch (e) { return canvas; }
    };
    if (window.CanvasRenderingContext2D) { const rawGetImageData = CanvasRenderingContext2D.prototype.getImageData; safeDefine(CanvasRenderingContext2D.prototype, 'getImageData', { value: markNative(function() { return mutateImageData(rawGetImageData.apply(this, arguments)); }, 'getImageData'), configurable: true }); }
    if (window.HTMLCanvasElement) { const rawToDataURL = HTMLCanvasElement.prototype.toDataURL; safeDefine(HTMLCanvasElement.prototype, 'toDataURL', { value: markNative(function() { return rawToDataURL.apply(cloneCanvasWithStableNoise(this), arguments); }, 'toDataURL'), configurable: true }); const rawToBlob = HTMLCanvasElement.prototype.toBlob; if (rawToBlob) safeDefine(HTMLCanvasElement.prototype, 'toBlob', { value: markNative(function(callback, type, quality) { const target = cloneCanvasWithStableNoise(this); return rawToBlob.call(target, callback, type, quality); }, 'toBlob'), configurable: true }); }
    if (window.OffscreenCanvas) { const rawConvertToBlob = OffscreenCanvas.prototype.convertToBlob; if (rawConvertToBlob) safeDefine(OffscreenCanvas.prototype, 'convertToBlob', { value: markNative(function() { return rawConvertToBlob.apply(cloneOffscreenWithStableNoise(this), arguments); }, 'convertToBlob'), configurable: true }); const rawOffscreenToBlob = OffscreenCanvas.prototype.toBlob; if (rawOffscreenToBlob) safeDefine(OffscreenCanvas.prototype, 'toBlob', { value: markNative(function() { return rawOffscreenToBlob.apply(cloneOffscreenWithStableNoise(this), arguments); }, 'toBlob'), configurable: true }); }

    const audioNoise = Number(fp.audioNoise || 0);
    const audioFixedIndex = Math.max(0, Number(fp.audioFixedIndex || 0));
    const audioFakedArrays = new WeakMap();
    const audioFloatCache = new Map();
    const audioIntCache = new Map();
    const hashAudioArray = (data) => { try { let hash = `${data.length}:`; const step = Math.max(1, Math.floor(data.length / 16)); for (let i = audioFixedIndex % step; i < data.length; i += step) hash += `${i}:${data[i]};`; return hash; } catch (e) { return String(data && data.length); } };
    const fakeAudioArray = (data) => {
        try {
            if (!data || !data.length || !audioNoise) return data;
            if (audioFakedArrays.get(data)) return data;
            const cache = data instanceof Float32Array ? audioFloatCache : audioIntCache;
            const hash = hashAudioArray(data);
            if (cache.has(hash)) { data.set(cache.get(hash)); audioFakedArrays.set(data, true); return data; }
            const original = cloneArrayLike(data);
            const step = Math.max(1, Math.floor(data.length / 32));
            for (let i = audioFixedIndex % step; i < data.length; i += step) {
                if (data instanceof Float32Array) data[i] = data[i] + (data[i] === 0 ? audioNoise : data[i] * audioNoise);
                else data[i] = Math.max(0, Math.min(255, data[i] + (audioNoise > 0 ? 1 : -1)));
            }
            cache.set(hash, cloneArrayLike(data));
            cache.set(hashAudioArray(data), cloneArrayLike(data));
            audioFakedArrays.set(data, true);
            return data;
        } catch (e) { return data; }
    };
    if (window.AudioBuffer) {
        if (AudioBuffer.prototype.getChannelData) { const rawGetChannelData = AudioBuffer.prototype.getChannelData; safeDefine(AudioBuffer.prototype, 'getChannelData', { value: markNative(function() { return fakeAudioArray(rawGetChannelData.apply(this, arguments)); }, 'getChannelData'), configurable: true }); }
        if (AudioBuffer.prototype.copyFromChannel) { const rawCopyFromChannel = AudioBuffer.prototype.copyFromChannel; safeDefine(AudioBuffer.prototype, 'copyFromChannel', { value: markNative(function(destination, channelNumber, startInChannel) { const result = rawCopyFromChannel.apply(this, arguments); fakeAudioArray(destination); return result; }, 'copyFromChannel'), configurable: true }); }
    }
    if (window.AnalyserNode) {
        ['getFloatFrequencyData', 'getFloatTimeDomainData'].forEach((name) => { const raw = AnalyserNode.prototype[name]; if (raw) safeDefine(AnalyserNode.prototype, name, { value: markNative(function(array) { const result = raw.apply(this, arguments); fakeAudioArray(array); return result; }, name), configurable: true }); });
        ['getByteFrequencyData', 'getByteTimeDomainData'].forEach((name) => { const raw = AnalyserNode.prototype[name]; if (raw) safeDefine(AnalyserNode.prototype, name, { value: markNative(function(array) { const result = raw.apply(this, arguments); fakeAudioArray(array); return result; }, name), configurable: true }); });
    }
    [window.BiquadFilterNode, window.IIRFilterNode].forEach((Ctor) => { if (!Ctor || !Ctor.prototype || !Ctor.prototype.getFrequencyResponse) return; const raw = Ctor.prototype.getFrequencyResponse; safeDefine(Ctor.prototype, 'getFrequencyResponse', { value: markNative(function(frequencyArray, magResponseOutput, phaseResponseOutput) { const result = raw.apply(this, arguments); fakeAudioArray(magResponseOutput); fakeAudioArray(phaseResponseOutput); return result; }, 'getFrequencyResponse'), configurable: true }); });

    // CanvasBlocker-style central registry for remaining readout APIs.
    // Inventory mirrored from CanvasBlocker changedFunctions/changedGetters: Canvas, DOMRect, SVG,
    // TextMetrics, Window, Screen/visualViewport, History, Navigator/StorageManager.
    const canvasBlockerChangedFunctions = [
        'CanvasRenderingContext2D.prototype.isPointInPath',
        'CanvasRenderingContext2D.prototype.isPointInStroke',
        'CanvasRenderingContext2D.prototype.fillText',
        'CanvasRenderingContext2D.prototype.strokeText',
        'HTMLCanvasElement.prototype.mozGetAsFile',
        'StorageManager.prototype.estimate',
        'Element.prototype.getBoundingClientRect',
        'Range.prototype.getClientRects',
        'SVGGraphicsElement.prototype.getBBox',
        'SVGGeometryElement.prototype.getTotalLength',
        'SVGTextContentElement.prototype.getComputedTextLength',
        'SVGTextContentElement.prototype.getSubStringLength',
        'SVGTextContentElement.prototype.getStartPositionOfChar',
        'SVGTextContentElement.prototype.getEndPositionOfChar',
        'SVGTextContentElement.prototype.getExtentOfChar',
        'SVGGeometryElement.prototype.getPointAtLength'
    ];
    const canvasBlockerChangedGetters = [
        'History.prototype.length',
        'Window.prototype.name',
        'Window.prototype.opener',
        'TextMetrics.prototype.width',
        'TextMetrics.prototype.actualBoundingBoxAscent',
        'TextMetrics.prototype.actualBoundingBoxDescent',
        'TextMetrics.prototype.actualBoundingBoxLeft',
        'TextMetrics.prototype.actualBoundingBoxRight',
        'TextMetrics.prototype.alphabeticBaseline',
        'TextMetrics.prototype.emHeightAscent',
        'TextMetrics.prototype.emHeightDescent',
        'TextMetrics.prototype.fontBoundingBoxAscent',
        'TextMetrics.prototype.fontBoundingBoxDescent',
        'TextMetrics.prototype.hangingBaseline',
        'TextMetrics.prototype.ideographicBaseline',
        'DOMRect.prototype.x', 'DOMRect.prototype.y', 'DOMRect.prototype.width', 'DOMRect.prototype.height',
        'DOMRect.prototype.left', 'DOMRect.prototype.right', 'DOMRect.prototype.top', 'DOMRect.prototype.bottom',
        'IntersectionObserverEntry.prototype.intersectionRect',
        'IntersectionObserverEntry.prototype.boundingClientRect',
        'IntersectionObserverEntry.prototype.rootBounds',
        'visualViewport'
    ];
    const stableGeometryNoise = Number(fp.geometryNoise || 0.001);
    const geometryValueCache = new Map();
    const registeredRects = new WeakMap();
    const registeredRectValues = new WeakMap();
    const fakeDOMRectReadout = (value) => {
        try {
            if (typeof value !== 'number' || !Number.isFinite(value)) return value;
            const key = String(value);
            if (geometryValueCache.has(key)) return geometryValueCache.get(key);
            const faked = value + stableGeometryNoise;
            geometryValueCache.set(key, faked);
            geometryValueCache.set(String(faked), faked);
            return faked;
        } catch (e) { return value; }
    };
    const fakeDOMPointReadout = (point) => {
        try {
            if (!point) return point;
            if (window.DOMPoint && point instanceof DOMPoint) return new DOMPoint(fakeDOMRectReadout(point.x), fakeDOMRectReadout(point.y), fakeDOMRectReadout(point.z), fakeDOMRectReadout(point.w));
            point.x = fakeDOMRectReadout(point.x);
            point.y = fakeDOMRectReadout(point.y);
        } catch (e) {}
        return point;
    };
    const fakeDOMRectObject = (rect) => {
        try {
            if (!rect) return rect;
            if (registeredRects.has(rect)) return registeredRects.get(rect);
            const Ctor = rect.constructor || window.DOMRect;
            const rawX = Number(rect.x || 0);
            const rawY = Number(rect.y || 0);
            const rawWidth = Number(rect.width || 0);
            const rawHeight = Number(rect.height || 0);
            const x = fakeDOMRectReadout(rawX);
            const y = fakeDOMRectReadout(rawY);
            const width = fakeDOMRectReadout(rawWidth);
            const height = fakeDOMRectReadout(rawHeight);
            const fake = new Ctor(rawX, rawY, rawWidth, rawHeight);
            registeredRectValues.set(fake, {
                x, y, width, height,
                left: x,
                top: y,
                right: x + width,
                bottom: y + height,
            });
            registeredRects.set(rect, fake);
            return fake;
        } catch (e) { return rect; }
    };
    const fakeDOMRectList = (list) => {
        try {
            for (let i = 0; i < list.length; i += 1) registeredRects.set(list[i], fakeDOMRectObject(list[i]));
        } catch (e) {}
        return list;
    };
    const installFunction = (proto, name, wrapper) => {
        try {
            if (!proto || !proto[name]) return;
            const original = proto[name];
            safeDefine(proto, name, { value: markNative(wrapper(original), name), configurable: true, writable: true });
        } catch (e) {}
    };
    const findDescriptor = (proto, name) => {
        try {
            let current = proto;
            while (current) {
                const descriptor = Object.getOwnPropertyDescriptor(current, name);
                if (descriptor) return descriptor;
                current = Object.getPrototypeOf(current);
            }
        } catch (e) {}
        return null;
    };
    const installGetter = (proto, name, getter) => {
        try {
            if (!proto) return;
            const originalDescriptor = findDescriptor(proto, name);
            if (!originalDescriptor || typeof originalDescriptor.get !== 'function') return;
            safeDefine(proto, name, { get: markNative(function() { return getter.call(this, originalDescriptor, name); }, name), configurable: true });
        } catch (e) {}
    };

    if (window.CanvasRenderingContext2D) {
        installFunction(CanvasRenderingContext2D.prototype, 'isPointInPath', (original) => function() { return original.apply(this, arguments); });
        installFunction(CanvasRenderingContext2D.prototype, 'isPointInStroke', (original) => function() { return original.apply(this, arguments); });
        installFunction(CanvasRenderingContext2D.prototype, 'fillText', (original) => function() { return original.apply(this, arguments); });
        installFunction(CanvasRenderingContext2D.prototype, 'strokeText', (original) => function() { return original.apply(this, arguments); });
    }
    if (window.HTMLCanvasElement && HTMLCanvasElement.prototype.mozGetAsFile) {
        installFunction(HTMLCanvasElement.prototype, 'mozGetAsFile', (original) => function() { return original.apply(cloneCanvasWithStableNoise(this), arguments); });
    }
    if (navigator.storage && navigator.storage.estimate) {
        const rawEstimate = navigator.storage.estimate.bind(navigator.storage);
        safeDefine(navigator.storage, 'estimate', { value: markNative(function() { return rawEstimate().then((value) => Object.assign({}, value, { quota: 10 * 1024 * 1024 * 1024, usage: Math.min(value.usage || 0, 10 * 1024 * 1024 * 1024) })); }, 'estimate'), configurable: true });
    }
    if (window.StorageManager) {
        installFunction(StorageManager.prototype, 'estimate', (original) => function() { return original.apply(this, arguments).then((value) => Object.assign({}, value, { quota: 10 * 1024 * 1024 * 1024, usage: Math.min(value.usage || 0, 10 * 1024 * 1024 * 1024) })); });
    }
    installGetter(window.History && History.prototype, 'length', function() { return 2; }); // History.prototype, 'length'
    installGetter(window.Window && Window.prototype, 'name', function() { return ''; }); // Window.prototype, 'name'
    installGetter(window.Window && Window.prototype, 'opener', function() { return null; }); // Window.prototype, 'opener'
    ['width','actualBoundingBoxAscent','actualBoundingBoxDescent','actualBoundingBoxLeft','actualBoundingBoxRight','alphabeticBaseline','emHeightAscent','emHeightDescent','fontBoundingBoxAscent','fontBoundingBoxDescent','hangingBaseline','ideographicBaseline'].forEach((name) => {
        installGetter(window.TextMetrics && TextMetrics.prototype, name, function(desc) { const raw = desc && desc.get ? desc.get.call(this) : undefined; return fakeDOMRectReadout(raw); }); // TextMetrics.prototype, 'actualBoundingBoxAscent' TextMetrics.prototype, 'ideographicBaseline'
    });
    ['x','y','width','height','left','right','top','bottom'].forEach((name) => {
        [window.DOMRect && DOMRect.prototype, window.DOMRectReadOnly && DOMRectReadOnly.prototype, window.SVGRect && SVGRect.prototype].forEach((proto) => {
            installGetter(proto, name, function(desc, propName) {
                const mapped = registeredRectValues.get(this);
                if (mapped && propName in mapped) return mapped[propName];
                const raw = desc && desc.get ? desc.get.call(this) : undefined;
                return fakeDOMRectReadout(raw);
            });
        });
    });
    installFunction(window.Element && Element.prototype, 'getBoundingClientRect', (original) => function() { return fakeDOMRectObject(original.apply(this, arguments)); }); // Element.prototype, 'getBoundingClientRect'
    installFunction(window.Element && Element.prototype, 'getClientRects', (original) => function() { return fakeDOMRectList(original.apply(this, arguments)); });
    installFunction(window.Range && Range.prototype, 'getBoundingClientRect', (original) => function() { return fakeDOMRectObject(original.apply(this, arguments)); });
    installFunction(window.Range && Range.prototype, 'getClientRects', (original) => function() { return fakeDOMRectList(original.apply(this, arguments)); }); // Range.prototype, 'getClientRects'
    ['intersectionRect', 'boundingClientRect', 'rootBounds'].forEach((name) => installGetter(window.IntersectionObserverEntry && IntersectionObserverEntry.prototype, name, function(desc) { const raw = desc && desc.get ? desc.get.call(this) : undefined; return fakeDOMRectObject(raw); })); // IntersectionObserverEntry.prototype, 'intersectionRect' IntersectionObserverEntry.prototype, 'boundingClientRect' IntersectionObserverEntry.prototype, 'rootBounds'

    installFunction(window.SVGGraphicsElement && SVGGraphicsElement.prototype, 'getBBox', (original) => function() { return fakeDOMRectObject(original.apply(this, arguments)); }); // SVGGraphicsElement.prototype, 'getBBox'
    installFunction(window.SVGGeometryElement && SVGGeometryElement.prototype, 'getTotalLength', (original) => function() { return fakeDOMRectReadout(original.apply(this, arguments)); }); // SVGGeometryElement.prototype, 'getTotalLength'
    installFunction(window.SVGGeometryElement && SVGGeometryElement.prototype, 'getPointAtLength', (original) => function() { return fakeDOMPointReadout(original.apply(this, arguments)); }); // SVGGeometryElement.prototype, 'getPointAtLength'
    if (window.SVGPathElement) installFunction(SVGPathElement.prototype, 'getPointAtLength', (original) => function() { return fakeDOMPointReadout(original.apply(this, arguments)); });
    if (window.SVGTextContentElement) {
        installFunction(SVGTextContentElement.prototype, 'getComputedTextLength', (original) => function() { return fakeDOMRectReadout(original.apply(this, arguments)); }); // SVGTextContentElement.prototype, 'getComputedTextLength'
        installFunction(SVGTextContentElement.prototype, 'getSubStringLength', (original) => function() { return fakeDOMRectReadout(original.apply(this, arguments)); }); // SVGTextContentElement.prototype, 'getSubStringLength'
        installFunction(SVGTextContentElement.prototype, 'getStartPositionOfChar', (original) => function() { return fakeDOMPointReadout(original.apply(this, arguments)); }); // SVGTextContentElement.prototype, 'getStartPositionOfChar'
        installFunction(SVGTextContentElement.prototype, 'getEndPositionOfChar', (original) => function() { return fakeDOMPointReadout(original.apply(this, arguments)); }); // SVGTextContentElement.prototype, 'getEndPositionOfChar'
        installFunction(SVGTextContentElement.prototype, 'getExtentOfChar', (original) => function() { return fakeDOMRectObject(original.apply(this, arguments)); }); // SVGTextContentElement.prototype, 'getExtentOfChar'
    }
    if (window.visualViewport) {
        ['width','height','scale','offsetLeft','offsetTop','pageLeft','pageTop'].forEach((name) => installGetter(Object.getPrototypeOf(visualViewport), name, function(desc) { const raw = desc && desc.get ? desc.get.call(this) : undefined; return name === 'scale' ? raw : fakeDOMRectReadout(raw); }));
    }

    if (shouldExposeChromium && !window.chrome) safeDefine(window, 'chrome', { value: {}, configurable: true });
    // 微信/Soul WebView 场景需要保留 Battery API，目标客服脚本会收集移动端环境字段
    if (!(fp.wechatRuntime && fp.wechatRuntime.enabled)) {
        if (!(fp.soulRuntime && fp.soulRuntime.enabled)) {
            safeDelete(Navigator.prototype, 'getBattery');
            safeDelete(navigator, 'getBattery');
        }
    }
})();
"""
    return js.replace("__FP_PROFILE__", profile_json)


def chromium_webrtc_args():
    """Chromium 启动参数：限制/禁用 WebRTC 直连泄漏。"""
    return [
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--disable-webrtc-multiple-routes",
        "--disable-webrtc-hw-decoding",
        "--disable-webrtc-hw-encoding",
        "--enforce-webrtc-ip-permission-check",
    ]


def firefox_webrtc_prefs():
    """Firefox 启动偏好：禁用 WebRTC。"""
    return {
        "media.peerconnection.enabled": False,
        "media.navigator.enabled": False,
        "media.getusermedia.screensharing.enabled": False,
        "media.peerconnection.ice.no_host": True,
        "media.peerconnection.ice.proxy_only_if_behind_proxy": True,
        "media.peerconnection.ice.default_address_only": True,
    }


def firefox_fingerprint_prefs(device, fingerprint_profile=None):
    """Firefox 启动偏好：配合 init script 做 headless/自动化与移动指纹伪装。"""
    device = device or {}
    profile = fingerprint_profile or build_fingerprint_profile(device)
    return {
        # 与 Playwright context 注入的完整原始 UA、平台、语言保持一致。
        "general.useragent.override": str(
            device.get("userAgent") or profile["userAgent"]
        ),
        "general.platform.override": str(profile["platform"]),
        "intl.accept_languages": "zh-CN, zh, en-US, en",
        # 降低 Firefox/Marionette/WebDriver/headless 可见面，JS 层仍会最早覆盖 navigator.webdriver。
        "dom.webdriver.enabled": False,
        "general.webdriver.override": False,
        "marionette.enabled": False,
        "devtools.debugger.remote-enabled": False,
        "devtools.chrome.enabled": False,
        # 禁止 Firefox RFP 接管屏幕/时区/UA，避免和设备配置、JS 指纹层互相打架。
        "privacy.resistFingerprinting": False,
        "privacy.resistFingerprinting.letterboxing": False,
        # 保持 WebGL 可用，由 Ruln fingerprint_spoof_js 统一伪装参数/readPixels/hash。
        "webgl.disabled": False,
        "webgl.force-enabled": True,
        "webgl.enable-webgl2": True,
        "webgl.min_capability_mode": False,
        "webgl.disable-fail-if-major-performance-caveat": True,
        # 权限/通知类弹窗不打断专注模式，且减少权限探测差异。
        "permissions.default.geo": 2,
        "dom.webnotifications.enabled": False,
        "dom.push.enabled": False,
        # Firefox 原生硬件并发/触摸覆盖项，和 JS profile 保持一致。
        "general.deviceMemory.override": profile["deviceMemory"],
        "general.maxTouchPoints.override": profile["maxTouchPoints"],
        **firefox_webrtc_prefs(),
    }


def editGPU(
    vendor,
    renderer,
    angleRenderer,
    webkit,
    webglVersion,
    glslVersion,
    maxTextureSize,
    mediaType,
    eValue,
    height,
):
    """旧接口保留：只负责媒体 codec 结果模拟，Canvas/WebGL 统一交给 fingerprint_spoof_js。"""
    _ = (
        vendor,
        renderer,
        angleRenderer,
        webkit,
        webglVersion,
        glslVersion,
        maxTextureSize,
        eValue,
        height,
    )
    return f"""
(() => {{
    const rawCanPlayType = HTMLMediaElement.prototype.canPlayType;
    Object.defineProperty(HTMLMediaElement.prototype, 'canPlayType', {{
        value: function(type) {{
{mediaType}
            return rawCanPlayType.call(this, type);
        }},
        configurable: true,
        writable: true
    }});
}})();
"""


# E函数数据
#     else if (t[0] === 36348) return 30;   // gl.FRAMEBUFFER_ATTACHMENT_COLOR_ENCODING
#     else if (t[0] === 36347) return getRandomNumber(12, 13);     // gl.FRAMEBUFFER_ATTACHMENT_COMPONENT_TYPE
#     else if (t[0] === 34076) return getRandomNumber(14, 15);     // gl.FRAMEBUFFER_COMPLETE
#     else if (t[0] === 34024) return getRandomNumber([14, 15]);     // gl.DEPTH_COMPONENT16
#     else if (t[0] === 3386) return getRandomNumber(13, 15);     // gl.LINE_WIDTH
#     else if (t[0] === 3413) return getRandomNumber(1, 4);  // gl.STENCIL_BITS
#     else if (t[0] === 3412) return getRandomNumber(1, 4);  // gl.DEPTH_BITS
#     else if (t[0] === 3411) return getRandomNumber(1, 4);  // gl.SAMPLES
#     else if (t[0] === 3410) return getRandomNumber(1, 4);  // gl.STENCIL_BITS
#     else if (t[0] === 34047) return getRandomNumber(1, 4); // gl.FRAMEBUFFER_INCOMPLETE_ATTACHMENT
#     else if (t[0] === 34930) return getRandomNumber(1, 4); // gl.RENDERBUFFER
#     else if (t[0] === 34921) return getRandomNumber(1, 4); // gl.RENDERBUFFER_WIDTH
#     else if (t[0] === 35660) return getRandomNumber(1, 4); // gl.FRAGMENT_SHADER
#     else if (t[0] === 35661) return getRandomNumber(4, 8);  // gl.VERTEX_SHADER
#     else if (t[0] === 36349) return getRandomNumber(10, 13);   // gl.FRAMEBUFFER_ATTACHMENT_COLOR_ENCODING
#     else if (t[0] === 33902) return getRandomFloatFromArray([0, 10, 11, 12, 13]); // gl.MAX_VIEWPORT_DIMS
#     else if (t[0] === 33901) return getRandomFloatFromArray([0, 10, 11, 12, 13]);   // gl.ALIASED_POINT_SIZE_RANGE
# E End

# D = function(n, e, t) {  //向canvas添加噪声
#     if (s || !!e.parentElement && e.parentElement.offsetHeight > 1 && e.parentElement.offsetWidth > 1 && e.offsetHeight > 0 && e.offsetWidth > 0 && e.style.display !== "none" && e.style.visibility !== "hidden" && e.style.opacity !== "0")
#         return n.apply(e, t);
#     if (t.length == 0 || t[0] === "image/png") {
#         const i = e.width
#             , f = e.height
#             , d = e.getContext("2d", {
#             willReadFrequently: !0
#         });
#         if (d !== null) {
#             const c = d.getImageData(0, 0, i, f)
#                 , u = Math.max(1, Math.floor(f / 7))
#                 , w = Math.max(1, Math.floor(i / 7));
#             for (let v = 0; v < f; v += u)
#                 for (let b = 0; b < i; b += w) {
#                     const p = (v + Math.floor(Math.random() * u)) * (i * 4) + (b + Math.floor(Math.random() * w)) * 4;
#                     p < c.data.length && (c.data[p + 0] = c.data[p + 0] + M.r,
#                     c.data[p + 1] = c.data[p + 1] + M.g,
#                     c.data[p + 2] = c.data[p + 2] + M.b)
#                 }
#             d.putImageData(c, 0, 0)
#         }
#     } else
#         t.length === 1 ? t.push(.5 + g) : t[1] > .9 ? t[1] = t[1] - g : t[1] = t[1] + g;
#     const r = n.apply(e, t);
#     return y({
#         type: "CANVAS",
#         occurredAt: Date.now(),
#         canvas: r,
#         canvasSize: e.width + "x" + e.height
#     }),
#     r
# };


# l("toDataURL", HTMLCanvasElement.prototype, D);

# window.addEventListener("message", function(n) {
#     if (n.data && n.data === "injectFrameFingerprint" && (n.preventDefault(),
#     n.stopPropagation(),
#     n.source)) {
#         const e = n.source;
#         e.HTMLCanvasElement && l("toDataURL", e.HTMLCanvasElement.prototype, D)
#     }
# }, !1);

# const x = function(n, e, t) {
#     if (s)
#         return n.apply(e, t);
#     const o = e.canvas;
#     if (o instanceof HTMLCanvasElement && !!o.parentElement && o.parentElement.offsetHeight > 1 && o.parentElement.offsetWidth > 1 && o.offsetHeight > 0 && o.offsetWidth > 0 && o.style.display !== "none" && o.style.visibility !== "hidden" && o.style.opacity !== "0")
#         return n.apply(e, t);
#     let r = -1;
#     if (t.length > 0 && (t[0].length ? r = 0 : t.length > 1 && t[1].length && (r = 1)),
#     r >= 0) {
#         let i = 0;
#         for (let f = 0; f < 4; f++) {
#             for (; i < t[r].length && t[r][i] === 0; i++)
#                 ;
#             if (i > t[r].length)
#                 break;
#             const d = t[r].constructor;
#             let c = 0;
#             if (d == Float32Array)
#                 c = (Math.random() * .05 + .1) * (Math.random() > .5 ? 1 : -1);
#             else if (d == Int16Array || d == Int32Array || d == Uint16Array || d == Uint32Array) {
#                 const u = Math.min(...t[r])
#                     , w = Math.max(...t[r]);
#                 c = Math.floor(Math.random() * (w - u + 1)) + u
#             }
#             t[r][i] += c,
#             i++
#         }
#     }
#     return y({
#         type: "WEBGL",
#         occurredAt: Date.now()
#     }),
#     n.apply(e, t)
# };

# l("bufferData", WebGLRenderingContext.prototype, x),
# l("bufferData", WebGL2RenderingContext.prototype, x);

# l("getChannelData", AudioBuffer.prototype, function(n, e, t) {
#     const o = n.apply(e, t);
#     if (s)
#         return o;
#     y({
#         type: "AUDIO",
#         occurredAt: Date.now()
#     });
#     for (let a = 0; a < o.length; a += o.length / 10)
#         a += Math.floor(Math.random() * o.length / 10),
#         a >= o.length && (a = o.length - 1),
#         o[a] += Math.random() * 1e-7 - 5e-8;
#     return o
# });

# // l("getContext", HTMLCanvasElement.prototype, function(n, e, t) {
# //    return n.apply(e, t)
# // });

# // l("toDataURL", HTMLCanvasElement.prototype, D);

# // {
# //     let n = function(a) {
# //         return t ? !0 : (o.add(a),
# //         o.size > 300 ? (t = !0,
# //         o.clear(),
# //         y({
# //             type: "FONT",
# //             occurredAt: Date.now()
# //         }),
# //         !0) : !1)
# //     }
# //         , e = function(a, r, i) {
# //         try {
# //             return r === HTMLElement.prototype ? void 0 : s ? Reflect.apply(a, r, i) : r.tagName !== "IMG" && r.childElementCount === 0 && n(r.style.fontFamily) ? Reflect.apply(a, r, i) + Math.random() * .1 - .05 : Reflect.apply(a, r, i)
# //         } catch {}
# //     }
# //         , t = !1
# //         , o = new Set;
# //     Object.defineProperty(HTMLElement.prototype, "offsetHeight", {
# //         get: new Proxy(Object.getOwnPropertyDescriptor(HTMLElement.prototype, "offsetHeight").get,{
# //             apply(a, r, i) {
# //                 return e(a, r, i)
# //             }
# //         })
# //     }),
# //     Object.defineProperty(HTMLElement.prototype, "offsetWidth", {
# //         get: new Proxy(Object.getOwnPropertyDescriptor(HTMLElement.prototype, "offsetWidth").get,{
# //             apply(a, r, i) {
# //                 return e(a, r, i)
# //             }
# //         })
# //     })
# // };


#: UA 家族判据（与 fingerprint_spoof_js() 里的 isSafariLike / shouldExposeChromium
#: 同一套口径，见本文件 :1029-1038；改动需两侧同步）。
_SAFARI_ONLY_UA_RE = re.compile(r"iPhone|iPad|iPod", re.IGNORECASE)
_SAFARI_TOKEN_UA_RE = re.compile(r"Safari", re.IGNORECASE)
_CHROMIUM_FAMILY_UA_RE = re.compile(r"Chrome|Chromium|CriOS|FxiOS|Edg|OPR", re.IGNORECASE)


def ua_is_safari_like(user_agent):
    """这条 UA 是否属于 Safari / iOS 家族（同 fingerprint_spoof_js 的 isSafariLike）。"""
    text = str(user_agent or "")
    if _SAFARI_ONLY_UA_RE.search(text):
        return True
    return bool(
        _SAFARI_TOKEN_UA_RE.search(text) and not _CHROMIUM_FAMILY_UA_RE.search(text)
    )


def should_strip_user_agent_data(device):
    """缺陷 A（计划书 §4.5）：只有 Safari/iOS 家族删 navigator.userAgentData。

    Chrome 家族必须保留：HTTP 头里的 sec-ch-ua* 由驱动 metadata 下发，JS 侧再把手
    navigator.userAgentData 删掉，等于自己造出「头里有、JS 里没有」的矛盾——正是
    fingerprint_spoof_js() 注释（本文件 :1050-1053）担心的那件事。iOS/Chrome（CriOS）
    落在 Safari 家族里，仍然删（真实 iOS 浏览器没有 UA-CH）。
    """
    return ua_is_safari_like((device or {}).get("userAgent"))


# 模拟微信
async def wechatRulnAsync(context, device, path, fingerprint_seed=None):
    # context 是浏览器驱动契约的 DriverContext（libs/browser_driver/contract.py），
    # 本模块只用到它的 add_init_script 通道，JS 脚本本身与内核无关（计划书 §4.4）。
    # 必须最早注入：绕过 webdriver/headless/Playwright、F12/右键、DevTools 尺寸检测等反调试逻辑。
    await _maybe_await(context.add_init_script(anti_debug_bypass_js()))

    # 避免被检测爬虫，使用js注入隐藏特征
    # jspath = os.path.join(path,'js/stealth.min.js')
    # with open(jspath) as f:
    #     js = f.read()
    #     context.add_init_script(js)

    # 缺陷 A（计划书 §4.5）：userAgentData 按 UA 家族处理，标记在注入前替换。
    strip_user_agent_data_js = (
        """if ('userAgentData' in navigator) {
            delete Object.getPrototypeOf(navigator).userAgentData;
        };"""
        if should_strip_user_agent_data(device)
        else ""
    )
    await _maybe_await(
        context.add_init_script(
            """
        if ('oscpu' in navigator){
            delete Object.getPrototypeOf(navigator).oscpu;  
        };
        if ('isExtended' in screen) {
            delete Object.getPrototypeOf(screen).isExtended;                
        };
        // 缺陷 A：下面这块由 should_strip_user_agent_data() 决定是否出现——
        // Safari/iOS 家族删（真实 Safari 没有 UA-CH），Chrome 家族保留（JS 侧
        // userAgentData 与驱动下发的 sec-ch-ua* 同源）。
@KUN_USER_AGENT_DATA_STRIP@
        if ('bluetooth' in navigator) {
            delete Object.getPrototypeOf(navigator).bluetooth;
        };
        if ('clipboard' in navigator) {
            delete Object.getPrototypeOf(navigator).clipboard;
        };
        if ('credentials' in navigator) {
            delete Object.getPrototypeOf(navigator).credentials;
        };
        if ('gpu' in navigator) {
            delete Object.getPrototypeOf(navigator).gpu;
        };
        if ('hid' in navigator) {
            delete Object.getPrototypeOf(navigator).hid;
        };
        if ('keyboard' in navigator) {
            delete Object.getPrototypeOf(navigator).keyboard;
        };
        if ('locks' in navigator) {
            delete Object.getPrototypeOf(navigator).locks;
        };
        if ('login' in navigator) {
            delete Object.getPrototypeOf(navigator).login;
        };     
        if ('managed' in navigator) {
            delete Object.getPrototypeOf(navigator).managed;
        };
        if ('mediaDevices' in navigator) {
            delete Object.getPrototypeOf(navigator).mediaDevices;
        };
        if ('pdfViewerEnabled' in navigator) {
            delete Object.getPrototypeOf(navigator).pdfViewerEnabled;
        };
        if ('presentation' in navigator) {
            delete Object.getPrototypeOf(navigator).presentation;
        };
        if ('serial' in navigator) {
            delete Object.getPrototypeOf(navigator).serial;
        };       
        if ('serviceWorker' in navigator) {
            delete Object.getPrototypeOf(navigator).serviceWorker;
        };     
        if ('storage' in navigator) {
            delete Object.getPrototypeOf(navigator).storage;
        };
        if ('storageBuckets' in navigator) {
            delete Object.getPrototypeOf(navigator).storageBuckets;
        };
        if ('usb' in navigator) {
            delete Object.getPrototypeOf(navigator).usb;
        };
        if ('virtualKeyboard' in navigator) {
            delete Object.getPrototypeOf(navigator).virtualKeyboard;
        };
        if ('wakeLock' in navigator) {
            delete Object.getPrototypeOf(navigator).wakeLock;
        };  
        if ('windowControlsOverlay' in navigator) {
            delete Object.getPrototypeOf(navigator).windowControlsOverlay;
        };
        if ('xr' in navigator) {
            delete Object.getPrototypeOf(navigator).xr;
        }; 
        if ('navigation' in window) {
            delete Object.getPrototypeOf(window).navigation;           
        };
        if ('GPU' in window) {
            delete Object.getPrototypeOf(window).GPU;           
        };
        if ('GPUAdapter' in window) {
            delete Object.getPrototypeOf(window).GPUAdapter;           
        };
        if ('GPUAdapterInfo' in window) {
            delete Object.getPrototypeOf(window).GPUAdapterInfo;           
        };
        if ('GPUBindGroup' in window) {
            delete Object.getPrototypeOf(window).GPUBindGroup;           
        };
        if ('GPUBindGroupLayout' in window) {
            delete Object.getPrototypeOf(window).GPUBindGroupLayout;           
        };   
        if ('GPUBuffer' in window) {
            delete Object.getPrototypeOf(window).GPUBuffer;           
        };
        if ('GPUBufferUsage' in window) {
            delete Object.getPrototypeOf(window).GPUBufferUsage;           
        };
        if ('GPUCanvasContext' in window) {
            delete Object.getPrototypeOf(window).GPUCanvasContext;           
        };
        if ('GPUColorWrite' in window) {
            delete Object.getPrototypeOf(window).GPUColorWrite;           
        };
        if ('GPUCommandBuffer' in window) {
            delete Object.getPrototypeOf(window).GPUCommandBuffer;           
        };
        if ('GPUCommandEncoder' in window) {
            delete Object.getPrototypeOf(window).GPUCommandEncoder;           
        };  
        if ('GPUCompilationInfo' in window) {
            delete Object.getPrototypeOf(window).GPUCompilationInfo;           
        };
        if ('GPUCompilationMessage' in window) {
            delete Object.getPrototypeOf(window).GPUCompilationMessage;           
        };
        if ('GPUComputePassEncoder' in window) {
            delete Object.getPrototypeOf(window).GPUComputePassEncoder;           
        };
        if ('GPUComputePipeline' in window) {
            delete Object.getPrototypeOf(window).GPUComputePipeline;           
        };
        if ('GPUDevice' in window) {
            delete Object.getPrototypeOf(window).GPUDevice;           
        };
        if ('GPUDeviceLostInfo' in window) {
            delete Object.getPrototypeOf(window).GPUDeviceLostInfo;           
        };   
        if ('GPUError' in window) {
            delete Object.getPrototypeOf(window).GPUError;           
        };
        if ('GPUExternalTexture' in window) {
            delete Object.getPrototypeOf(window).GPUExternalTexture;           
        };
        if ('GPUInternalError' in window) {
            delete Object.getPrototypeOf(window).GPUInternalError;           
        };
        if ('GPUMapMode' in window) {
            delete Object.getPrototypeOf(window).GPUMapMode;           
        };
        if ('GPUOutOfMemoryError' in window) {
            delete Object.getPrototypeOf(window).GPUOutOfMemoryError;           
        };
        if ('GPUPipelineError' in window) {
            delete Object.getPrototypeOf(window).GPUPipelineError;           
        }; 
        if ('GPUPipelineLayout' in window) {
            delete Object.getPrototypeOf(window).GPUPipelineLayout;           
        };
        if ('GPUQuerySet' in window) {
            delete Object.getPrototypeOf(window).GPUQuerySet;           
        };
        if ('GPUQueue' in window) {
            delete Object.getPrototypeOf(window).GPUQueue;           
        };
        if ('GPURenderBundle' in window) {
            delete Object.getPrototypeOf(window).GPURenderBundle;           
        };
        if ('GPURenderBundleEncoder' in window) {
            delete Object.getPrototypeOf(window).GPURenderBundleEncoder;           
        };
        if ('GPURenderPassEncoder' in window) {
            delete Object.getPrototypeOf(window).GPURenderPassEncoder;           
        };   
        if ('GPURenderPipeline' in window) {
            delete Object.getPrototypeOf(window).GPURenderPipeline;           
        };
        if ('GPUSampler' in window) {
            delete Object.getPrototypeOf(window).GPUSampler;           
        };
        if ('GPUShaderModule' in window) {
            delete Object.getPrototypeOf(window).GPUShaderModule;           
        };
        if ('GPUShaderStage' in window) {
            delete Object.getPrototypeOf(window).GPUShaderStage;           
        };
        if ('GPUSupportedFeatures' in window) {
            delete Object.getPrototypeOf(window).GPUSupportedFeatures;           
        };
        if ('GPUSupportedLimits' in window) {
            delete Object.getPrototypeOf(window).GPUSupportedLimits;           
        };
        if ('GPUTexture' in window) {
            delete Object.getPrototypeOf(window).GPUTexture;           
        };   
        if ('GPUTextureUsage' in window) {
            delete Object.getPrototypeOf(window).GPUTextureUsage;           
        };
        if ('GPUTextureView' in window) {
            delete Object.getPrototypeOf(window).GPUTextureView;           
        };
        if ('GPUUncapturedErrorEvent' in window) {
            delete Object.getPrototypeOf(window).GPUUncapturedErrorEvent;           
        };
        if ('GPUValidationError' in window) {
            delete Object.getPrototypeOf(window).GPUValidationError;           
        };
        if ('MIDIAccess' in window) {
            delete Object.getPrototypeOf(window).MIDIAccess;           
        };
        if ('MIDIConnectionEvent' in window) {
            delete Object.getPrototypeOf(window).MIDIConnectionEvent;           
        };
        if ('MIDIInput' in window) {
            delete Object.getPrototypeOf(window).MIDIInput;           
        };
        if ('MIDIInputMap' in window) {
            delete Object.getPrototypeOf(window).MIDIInputMap;           
        };
        if ('MIDIMessageEvent' in window) {
            delete Object.getPrototypeOf(window).MIDIMessageEvent;           
        };
        if ('MIDIOutput' in window) {
            delete Object.getPrototypeOf(window).MIDIOutput;           
        };
        if ('MIDIOutputMap' in window) {
            delete Object.getPrototypeOf(window).MIDIOutputMap;           
        };
        if ('MIDIPort' in window) {
            delete Object.getPrototypeOf(window).MIDIPort;           
        };         
        if ('NavigateEvent' in window) {
            delete Object.getPrototypeOf(window).NavigateEvent;           
        };
        if ('Navigation' in window) {
            delete Object.getPrototypeOf(window).Navigation;           
        };
        if ('NavigationActivation' in window) {
            delete Object.getPrototypeOf(window).NavigationActivation;           
        };
        if ('NavigationCurrentEntryChangeEvent' in window) {
            delete Object.getPrototypeOf(window).NavigationCurrentEntryChangeEvent;           
        };
        if ('NavigationDestination' in window) {
            delete Object.getPrototypeOf(window).NavigationDestination;           
        };
        if ('NavigationHistoryEntry' in window) {
            delete Object.getPrototypeOf(window).NavigationHistoryEntry;           
        };
        if ('NavigationPreloadManager' in window) {
            delete Object.getPrototypeOf(window).NavigationPreloadManager;           
        };
        if ('NavigationTransition' in window) {
            delete Object.getPrototypeOf(window).NavigationTransition;           
        };
        if ('NavigatorLogin' in window) {
            delete Object.getPrototypeOf(window).NavigatorLogin;           
        };
        if ('NavigatorManagedData' in window) {
            delete Object.getPrototypeOf(window).NavigatorManagedData;           
        };
        if ('Proxy' in window) {
            delete Object.getPrototypeOf(window).Proxy;           
        };
        if ('USB' in window) {
            delete Object.getPrototypeOf(window).USB;           
        };
        if ('USBAlternateInterface' in window) {
            delete Object.getPrototypeOf(window).USBAlternateInterface;           
        };                         
        if ('USBConfiguration' in window) {
            delete Object.getPrototypeOf(window).USBConfiguration;           
        };
        if ('USBConnectionEvent' in window) {
            delete Object.getPrototypeOf(window).USBConnectionEvent;           
        };
        if ('USBDevice' in window) {
            delete Object.getPrototypeOf(window).USBDevice;           
        };
        if ('USBEndpoint' in window) {
            delete Object.getPrototypeOf(window).USBEndpoint;           
        };
        if ('USBInTransferResult' in window) {
            delete Object.getPrototypeOf(window).USBInTransferResult;           
        };
        if ('USBInterface' in window) {
            delete Object.getPrototypeOf(window).USBInterface;           
        };
        if ('USBIsochronousInTransferPacket' in window) {
            delete Object.getPrototypeOf(window).USBIsochronousInTransferPacket;           
        };
        if ('USBIsochronousInTransferResult' in window) {
            delete Object.getPrototypeOf(window).USBIsochronousInTransferResult;           
        };
        if ('USBIsochronousOutTransferPacket' in window) {
            delete Object.getPrototypeOf(window).USBIsochronousOutTransferPacket;           
        };
        if ('USBIsochronousOutTransferResult' in window) {
            delete Object.getPrototypeOf(window).USBIsochronousOutTransferResult;           
        };
        if ('USBOutTransferResult' in window) {
            delete Object.getPrototypeOf(window).USBOutTransferResult;           
        };
    """.replace("@KUN_USER_AGENT_DATA_STRIP@", strip_user_agent_data_js)
        )
    )

    vendor = device["vendor"]
    renderer = device["renderer"]
    angleRenderer = "WebKit WebGL"
    webkit = "WebKit"
    webglVersion = "WebGL 1.0 (OpenGL ES 2.0 Chromium)"
    glslVersion = "WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)"
    maxTextureSize = 4090
    eValue = 0
    hValue = int(device["height"]) % 200
    mediaType = """
    if (type === 'video/mp4') {         // 1
        return 'maybe';
    };
    """

    if "iPhone" in device["userAgent"]:
        vendor = device["vendor"]
        renderer = device["renderer"]
        angleRenderer = "WebKit WebGL"
        webkit = "WebKit"
        webglVersion = "WebGL 1.0"
        glslVersion = "WebGL GLSL ES 1.0 (1.0)"
        maxTextureSize = 16384
        eValue = 1
        hValue = int(device["height"]) % 200
        mediaType = """
    if (type === 'video/mp4') {         // 1
        return 'maybe';
    };
    if (type === 'video/webm') {        // 2
        return '';
    };
    if (type === 'video/ogg') {         // 3
        return '';
    };
    if (type === 'video/3gpp\t') {      // 4
        return 'maybe';
    };
    if (type === 'video/x-matroska') {  // 5
        return '';
    };
    if (type === 'audio/mp4') {         // 6
        return 'maybe';
    };
    if (type === 'audio/mpeg') {        // 7
        return 'maybe';
    };
    if (type === 'audio/webm') {        // 8
        return '';
    };
    if (type === 'audio/ogg') {         // 9
        return '';
    };
    if (type === 'audio/wav') {         // 10
        return 'maybe';
    };
    if (type === 'audio/3gpp') {        // 11
        return 'maybe';
    };

"""

        # hardwareConcurrency 统一交给 fingerprint_spoof_js() 按 seed/device 生成，避免旧脚本 non-configurable 锁死。

    if "Android" in device["userAgent"]:
        vendor = device["vendor"]
        renderer = device["renderer"]
        angleRenderer = "WebKit WebGL"
        webkit = "WebKit"
        webglVersion = "WebGL 1.0 (OpenGL ES 2.0 Chromium)"
        glslVersion = "WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)"
        maxTextureSize = 4090
        hValue = int(device["height"]) % 200
        eValue = 0
        mediaType = """
    if (type === 'video/mp4') {         // 1
        return 'maybe';
    };
    if (type === 'video/webm') {        // 2
        return 'maybe';
    };
    if (type === 'video/ogg') {         // 3
        return 'maybe';
    };
    if (type === 'video/3gpp\t') {      // 4
        return 'maybe';
    };
    if (type === 'video/x-matroska') {  // 5
        return '';
    };
    if (type === 'audio/mp4') {         // 6
        return 'maybe';
    };
    if (type === 'audio/mpeg') {        // 7
        return 'probably';
    };
    if (type === 'audio/webm') {        // 8
        return 'maybe';
    };
    if (type === 'audio/ogg') {         // 9
        return 'maybe';
    };
    if (type === 'audio/wav') {         // 10
        return 'maybe';
    };
    if (type === 'audio/3gpp') {        // 11
        return '';
    };
"""

        # hardwareConcurrency 统一交给 fingerprint_spoof_js() 按 seed/device 生成，避免旧脚本 non-configurable 锁死。

        # Object.defineProperty(navigator, 'pdfViewerEnabled', {
        #     value: false,
        #     writable: false,
        #     enumerable: true
        # });

    # navigator/maxTouch/deviceMemory/webdriver/vendor 统一交给 fingerprint_spoof_js() 处理。
    # 旧版这里使用 non-configurable Object.defineProperty，会锁死属性并导致后续统一指纹层无法覆盖，
    # 尤其 webdriver 会发生重复 defineProperty 的浏览器运行时错误。

    # 当修改了platform信息就会被判断为模拟器
    # context.add_init_script("""
    #     Object.defineProperty(navigator, 'platform', {
    #         value: '%s'
    #     });

    #     if ('platform' in navigator) {
    #         delete Object.getPrototypeOf(navigator).platform;
    #     };
    # """%platform)

    js = editGPU(
        vendor,
        renderer,
        angleRenderer,
        webkit,
        webglVersion,
        glslVersion,
        maxTextureSize,
        mediaType,
        eValue,
        hValue,
    )
    await _maybe_await(context.add_init_script(js))

    # 最后注入统一指纹层：覆盖前面零散 navigator/WebGL/canvas 修改，保证同一 seed 稳定、同一 device 自洽。
    await _maybe_await(
        context.add_init_script(fingerprint_spoof_js(device, fingerprint_seed))
    )


def wechatRuln(context, device, path, fingerprint_seed=None):
    import asyncio

    return asyncio.run(wechatRulnAsync(context, device, path, fingerprint_seed))
