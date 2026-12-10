"""探针服务 Pydantic 数据模型规范。"""

from __future__ import annotations

from typing import Any
from pydantic import BaseModel, Field


class ProbePayload(BaseModel):
    """客户端探针上报的完整数据包。"""

    # 基础元数据
    sessionId: str = Field(default="", description="前端会话标识")
    clientTimestamp: int = Field(default=0, description="前端采集时间戳 (毫秒)")
    durationMs: float = Field(default=0.0, description="探针全部探测耗时 (毫秒)")

    # 1. 核心导航与环境
    navigator: dict[str, Any] = Field(default_factory=dict, description="Navigator 核心属性")
    userAgentData: dict[str, Any] = Field(default_factory=dict, description="Client Hints 高熵数据")

    # 2. 屏幕与视口
    screen: dict[str, Any] = Field(default_factory=dict, description="Screen 物理与逻辑尺寸")
    windowProps: dict[str, Any] = Field(default_factory=dict, description="Window 视口与坐标属性")

    # 3. WebGL 图形管线
    webgl: dict[str, Any] = Field(default_factory=dict, description="WebGL 1.0 渲染器与参数")
    webgl2: dict[str, Any] = Field(default_factory=dict, description="WebGL 2.0 渲染器与参数")

    # 4. Canvas 2D
    canvas2d: dict[str, Any] = Field(default_factory=dict, description="Canvas 2D 文本几何与哈希")

    # 5. Web Audio
    audio: dict[str, Any] = Field(default_factory=dict, description="声卡音频指纹与延迟参数")

    # 6. 宿主 APP JSBridge 与环境
    hostApp: dict[str, Any] = Field(default_factory=dict, description="宿主 APP (微信/QQ/Soul/抖音等) 注入对象与特征")

    # 7. 移动端与连接特性
    battery: dict[str, Any] = Field(default_factory=dict, description="电池状态 API")
    connection: dict[str, Any] = Field(default_factory=dict, description="网络连接状态 API")
    touch: dict[str, Any] = Field(default_factory=dict, description="触摸与多点触控支持")
    sensors: dict[str, Any] = Field(default_factory=dict, description="方向与传感器支持")

    # 8. 自动化与反爬探测
    automation: dict[str, Any] = Field(default_factory=dict, description="Webdriver 与 Headless 探测")

    # 9. 系统字体与外设
    fonts: list[str] = Field(default_factory=list, description="探测到的已安装系统字体")
    mediaDevices: dict[str, Any] = Field(default_factory=dict, description="音视频输入输出外设数量")

    # 10. 顶象对齐增强：时区、多仓存储、WebRTC、防篡改与内核上下文
    intl: dict[str, Any] = Field(default_factory=dict, description="时区与国际化环境 (Intl & Timezone)")
    storage: dict[str, Any] = Field(default_factory=dict, description="多仓本地存储与沙盒状态 (LocalStorage/IndexedDB/Cache)")
    webrtc: dict[str, Any] = Field(default_factory=dict, description="WebRTC 候选网络链路嗅探 (Local IP / ICE Candidates)")
    antiTamper: dict[str, Any] = Field(default_factory=dict, description="原生函数防篡改与 Hook 深度检测 (Anti-Tamper & Prototype)")
    blinkQuirks: dict[str, Any] = Field(default_factory=dict, description="Blink/WebKit 内核特有全局对象与上下文")
    dingxiang: dict[str, Any] = Field(default_factory=dict, description="顶象专属探测与 dxToken 捕获")


class SampleSummary(BaseModel):
    """用于看板列表展示的精简概要信息。"""

    id: int
    session_id: str
    created_at: str
    client_ip: str
    user_agent: str
    os_name: str
    browser_name: str
    app_detected: str
    vendor: str
    renderer: str
    screen_resolution: str
    pixel_ratio: float


class CompareRequest(BaseModel):
    """对比请求模型：对比真实样本与 KunKun 仿真指纹。"""

    sampleId: int = Field(description="真实样本 ID")
    kunkunMode: str = Field(default="soul", description="KunKun 仿真模式 (wechat/browser/qq/soul)")


class ExportRequest(BaseModel):
    """导出配置请求模型。"""

    sampleIds: list[int] = Field(description="待导出的样本 ID 列表")
    targetMode: str = Field(default="auto", description="导出的目标模式，auto 自动识别")
    appendToKunKun: bool = Field(default=False, description="是否直接合并进 KunKun 本地 DeviceDataDecode.json")
