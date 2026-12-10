"""真实设备指纹与 KunKun 仿真指纹差异对比与诊断分析引擎。"""

from __future__ import annotations

from typing import Any
from libs.Ruln import build_fingerprint_profile, fingerprint_spoof_js
from probe_service.exporter import convert_sample_to_kunkun_device
from probe_service.storage import get_sample_by_id


def compare_sample_with_kunkun_simulation(
    sample_id: int,
    kunkun_mode: str = "soul",
) -> dict[str, Any]:
    """对比真实设备采集的指纹数据与 KunKun Ruln 仿真输出的差异。"""
    raw_sample = get_sample_by_id(sample_id)
    if not raw_sample:
        raise ValueError(f"未找到样本 ID: {sample_id}")

    # 将真实样本提取为 KunKun 设备字典
    sim_input_device = convert_sample_to_kunkun_device(raw_sample)

    # 调用 KunKun 的实际指纹构建函数
    sim_profile = build_fingerprint_profile(sim_input_device)

    # 提取真实样本数据
    real_nav = raw_sample.get("navigator", {})
    real_screen = raw_sample.get("screen", {})
    real_win = raw_sample.get("windowProps", {})
    real_gl = raw_sample.get("webgl", {}) or raw_sample.get("webgl2", {})
    real_host = raw_sample.get("hostApp", {})
    real_touch = raw_sample.get("touch", {})
    real_intl = raw_sample.get("intl", {})
    real_anti = raw_sample.get("antiTamper", {})
    real_blink = raw_sample.get("blinkQuirks", {})
    real_dx = raw_sample.get("dingxiang", {})

    diffs: list[dict[str, Any]] = []
    matches: list[dict[str, Any]] = []

    def check_field(category: str, field_name: str, real_val: Any, sim_val: Any, is_critical: bool = False):
        is_match = real_val == sim_val
        item = {
            "category": category,
            "field": field_name,
            "real": real_val,
            "simulated": sim_val,
            "matched": is_match,
            "critical": is_critical,
        }
        if is_match:
            matches.append(item)
        else:
            diffs.append(item)

    # 1. 核心导航属性对比
    check_field("Navigator", "userAgent", real_nav.get("userAgent"), sim_profile.get("userAgent"), is_critical=True)
    check_field("Navigator", "platform", real_nav.get("platform"), sim_profile.get("platform"), is_critical=True)
    check_field("Navigator", "hardwareConcurrency", real_nav.get("hardwareConcurrency"), sim_profile.get("hardwareConcurrency"))
    check_field("Navigator", "maxTouchPoints", real_nav.get("maxTouchPoints"), sim_profile.get("maxTouchPoints"))

    # 2. 屏幕与视口对比
    sim_screen = sim_profile.get("screen", {})
    check_field("Screen", "width", real_screen.get("width"), sim_screen.get("width"))
    check_field("Screen", "height", real_screen.get("height"), sim_screen.get("height"))
    check_field("Screen", "devicePixelRatio", float(real_win.get("devicePixelRatio") or 1.0), float(sim_screen.get("devicePixelRatio") or 1.0))

    # 3. WebGL GPU 对比
    check_field("WebGL", "vendor", real_gl.get("unmaskedVendor"), sim_profile.get("webglVendor"), is_critical=True)
    check_field("WebGL", "renderer", real_gl.get("unmaskedRenderer"), sim_profile.get("webglRenderer"), is_critical=True)

    # 4. 运行模式与宿主桥接
    sim_runtime_mode = sim_profile.get("runtimeMode")
    check_field("Runtime", "runtimeMode", kunkun_mode, sim_runtime_mode, is_critical=True)

    # 5. 专属桥接对象检测
    host_bridges = real_host.get("bridges", {})
    if host_bridges.get("soulAppDetected"):
        has_soul_runtime = bool(sim_profile.get("soulRuntime", {}).get("enabled"))
        check_field("HostBridge", "soulRuntime.enabled", True, has_soul_runtime, is_critical=True)
        spoof_js = fingerprint_spoof_js(sim_input_device)
        soul_details = real_host.get("soulDetails", {})
        if soul_details.get("hasAEJSBridgeSync"):
            check_field("HostBridge", "AEJSBridgeSync", True, "AEJSBridgeSync" in spoof_js)
        if soul_details.get("hasAndroidObjectName"):
            check_field("HostBridge", "ANDROID_OBJECT_NAME", True, "ANDROID_OBJECT_NAME" in spoof_js)
        if soul_details.get("hasAEJSBridge"):
            check_field("HostBridge", "AEJSBridge", True, "AEJSBridge" in spoof_js)
        if soul_details.get("hasSoulEventCenter"):
            check_field("HostBridge", "SoulEventCenter", True, "SoulEventCenter" in spoof_js)
        if soul_details.get("browserTiming"):
            check_field("HostBridge", "BrowserTiming", True, "BrowserTiming" in spoof_js)
    if host_bridges.get("wechatDetected"):
        has_wechat_runtime = bool(sim_profile.get("wechatRuntime", {}).get("enabled"))
        check_field("HostBridge", "wechatRuntime.enabled", True, has_wechat_runtime, is_critical=True)
    if host_bridges.get("qqDetected"):
        has_qq_runtime = bool(sim_profile.get("qqRuntime", {}).get("enabled"))
        check_field("HostBridge", "qqRuntime.enabled", True, has_qq_runtime, is_critical=True)

    # 6. 顶象对齐维度：时区与防篡改环境诊断
    if real_intl.get("timezone"):
        check_field("Intl", "timezone", real_intl.get("timezone"), sim_profile.get("timezone", "Asia/Shanghai"), is_critical=True)

    if real_anti:
        check_field("AntiTamper", "isTampered", bool(real_anti.get("isTampered")), False, is_critical=True)
        if "toStringIntegrity" in real_anti:
            check_field("AntiTamper", "toStringIntegrity", bool(real_anti.get("toStringIntegrity")), True)
        if "webdriverOwnProp" in real_anti:
            check_field("AntiTamper", "webdriverOwnProp", bool(real_anti.get("webdriverOwnProp")), False)

    # 计算逼真度得分
    total_checks = len(matches) + len(diffs)
    critical_diffs = sum(1 for d in diffs if d.get("critical"))
    score = max(0, int(round((len(matches) / total_checks) * 100))) if total_checks else 100
    if critical_diffs > 0:
        score = min(score, 75)

    # 给出具体的代码与补全建议
    suggestions: list[str] = []
    for d in diffs:
        if d["field"] == "renderer":
            suggestions.append(f"GPU 渲染器不一致：真机为 {d['real']}，模拟为 {d['simulated']}。建议在 DeviceDataDecode.json 中校准该机型的 WebGL renderer 字段。")
        elif d["field"] == "platform":
            suggestions.append(f"平台标识 platform 不一致：真机为 {d['real']}，模拟为 {d['simulated']}。")
        elif d["field"] == "isTampered" and d["real"]:
            suggestions.append("⚠️ 环境防篡改体检失败：检测到原生 API Hook、Function.prototype.toString 异常或 webdriver 属性直接挂载在实例上，顶象风控将判定为作弊机器人！")
        elif d["field"] == "timezone":
            suggestions.append(f"时区不一致：真实环境时区为 {d['real']}，模拟为 {d['simulated']}。需确保 IP 与时区严格对应。")
        elif "Runtime" in d["field"]:
            suggestions.append(f"宿主运行模式不一致：当前选定模拟模式为 {kunkun_mode}，请确保在 KunKun 中切换到对应的 scanMode。")

    return {
        "sampleId": sample_id,
        "modeTested": kunkun_mode,
        "fidelityScore": score,
        "totalChecks": total_checks,
        "matchedCount": len(matches),
        "diffCount": len(diffs),
        "criticalDiffs": critical_diffs,
        "dxToken": real_dx.get("dxToken"),
        "hasDingXiangScript": real_dx.get("hasDingXiangScript", False),
        "matches": matches,
        "diffs": diffs,
        "suggestions": suggestions,
    }
