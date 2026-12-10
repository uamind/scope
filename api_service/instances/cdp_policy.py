"""CDP 方法级策略表（需求文档 §4.2 FR-2.5 / FR-2.6 / FR-6.8，附录 A）。

设计要点：

1. **集中一张表**（NFR-10）：指纹类方法与破坏性方法只在 DENIED_METHODS /
   ADMIN_ONLY_METHODS 两处声明，relay 只调用 CdpPolicy.evaluate；
2. **默认拦截不杀连接**：被拦截的方法回 CDP error -32601（err_code =
   cdp_policy_denied，见 §5.8），连接继续可用；
3. **角色**：observer 的 Input.* 与导航方法被拦截（FR-2.6 / AC-8），
   只读的 Page.captureScreenshot / DOM.* / Runtime.evaluate 放行；
4. **脚本注入默认放行**（FR-2.2 / 附录 A.4）：Playwright 与 Puppeteer 连上后都会用
   Page.addScriptToEvaluateOnNewDocument 安装各自的 utility script，Puppeteer 还会在
   connect 阶段同步等它，默认拦截会让 puppeteer-core / chrome-devtools-mcp 直接连不上；
   它只能注入页面 JS（Runtime.evaluate 本来就放行，等价能力已存在），真正破坏指纹的
   Emulation.* / Network.setUserAgentOverride 仍硬拦截。relay 对每次调用落一条
   kind=script 的 instance.action（只存摘要）做审计，见 SCRIPT_INJECTION_METHODS；
5. **admin 白名单**：§A.3 的其余「可配置放行」方法（Fetch.enable、Page.addScriptToEvaluateOnLoad、
   Target.createTarget / createBrowserContext / disposeBrowserContext、主标签关闭）
   默认拦截，admin 或白名单命中时放行；
   白名单来源优先级：CdpPolicy(admin_allow=...) > settings.instance_cdp_admin_allow
   > 环境变量 KUNKUN_INSTANCE_CDP_ADMIN_ALLOW（逗号分隔，启动时按 Domain.method 校验）；
6. **多标签**（P1 FR-2.7 / FR-2.11）：KUNKUN_INSTANCE_ALLOW_MULTI_TAB=1 时放行
   Target.createTarget（指纹一致性由 relay 的 bootstrap 兜住）；默认关闭时维持
   P0 单主标签，Target.createBrowserContext 始终在 admin 白名单里。

本模块不 import 任何浏览器后端，可在纯 Python 测试里直接断言策略表。
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from libs.kunkun_engine.errors import ErrCode

__all__ = [
    "ADMIN_ALLOW_ENV",
    "ADMIN_ONLY_METHODS",
    "ALLOWED_DOMAINS",
    "CDP_POLICY_ERR_CODE",
    "DENIED_METHODS",
    "OBSERVER_DENIED_METHODS",
    "OBSERVER_DENIED_PREFIXES",
    "POLICY_ERROR_CODE",
    "SCRIPT_INJECTION_METHODS",
    "CdpPolicy",
    "PolicyDecision",
    "parse_admin_allow",
    "policy_error_message",
]

#: CDP error code：方法不存在（策略层复用它表达「不支持/不许用」，§4.2 FR-2.5）
POLICY_ERROR_CODE: Final[int] = -32601
#: 被拦截时的稳定 err_code（与 §5.8 错误码表一致）
CDP_POLICY_ERR_CODE: Final[str] = ErrCode.CDP_POLICY_DENIED.value
#: admin 白名单环境变量（不新增配置字段，避免改 config.py）
ADMIN_ALLOW_ENV: Final[str] = "KUNKUN_INSTANCE_CDP_ADMIN_ALLOW"

#: §A.1 默认放行的域（保留给文档/测试断言；策略本身是「默认放行 + 黑名单」）
ALLOWED_DOMAINS: Final[tuple[str, ...]] = (
    "Page",
    "DOM",
    "Runtime",
    "Input",
    "Network",
    "Log",
    "Performance",
    "Accessibility",
    "Target",
    "Browser.getVersion",
    "SystemInfo.getInfo",
)

#: §A.2 默认拦截：改了就会破坏设备指纹一致性或直接破坏实例（不可通过 admin 放开）
DENIED_METHODS: Final[Mapping[str, str]] = {
    "Emulation.setUserAgentOverride": "改 UA，破坏设备一致性（FR-6.8）",
    "Emulation.setDeviceMetricsOverride": "改视口 / DPR / 触摸，破坏设备一致性（FR-6.8）",
    "Emulation.setTimezoneOverride": "改时区，破坏设备一致性（FR-6.8）",
    "Emulation.setLocaleOverride": "改语言，破坏设备一致性（FR-6.8）",
    "Emulation.setGeolocationOverride": "改地理位置，破坏设备一致性（FR-6.8）",
    "Emulation.setTouchEmulationEnabled": "改触摸能力，与设备记录不一致（FR-6.8）",
    "Emulation.setAutomationOverride": "改自动化标记，会暴露 navigator.webdriver（FR-1.3）",
    "Network.setUserAgentOverride": "改 UA 的另一条路（FR-6.8）",
    "Network.setExtraHTTPHeaders": "可伪造指纹相关请求头（Sec-CH-UA / UA）",
    "Browser.close": "会直接关闭实例所属浏览器（§A.2）",
    "Browser.crash": "会直接崩溃实例浏览器（§A.2）",
    "Page.setBypassCSP": "绕过页面 CSP，风险外溢（§A.2）",
    "Security.setIgnoreCertificateErrors": "放宽证书校验（§A.2）",
}

#: 默认放行但会记一条 script 审计动作的方法（兼容性 + 可观测性）
#:
#: FR-2.2 / 附录 A.4：Playwright 与 Puppeteer 连上后都会用
#: Page.addScriptToEvaluateOnNewDocument 安装各自的 utility script，Puppeteer 还会
#: 在 connect 阶段同步等待它，默认拦截会让 puppeteer-core / chrome-devtools-mcp 直接
#: 连不上。它只能注入页面 JS（Runtime.evaluate 本来就放行，等价能力已存在），
#: 而真正破坏指纹一致性的 Emulation.* / Network.setUserAgentOverride 仍然硬拦截；
#: 因此这里改为默认放行，但每次调用都落一条 kind=script 的 instance.action 以便审计。
SCRIPT_INJECTION_METHODS: Final[frozenset[str]] = frozenset(
    {"Page.addScriptToEvaluateOnNewDocument"}
)

#: §A.3 可配置放行：默认拦截，admin 或白名单命中时放行
ADMIN_ONLY_METHODS: Final[Mapping[str, str]] = {
    "Page.addScriptToEvaluateOnLoad": "可注入任意页面脚本（§A.3）",
    "Fetch.enable": "可拦截 / 改写全部请求（§A.3）",
    "Target.createTarget": "P0 只允许主标签，新标签没有指纹初始化（FR-2.11）",
    "Target.createBrowserContext": "P0 只允许主标签（FR-2.11）",
    "Target.disposeBrowserContext": "可销毁实例所在上下文（§A.3）",
    "Target.closeTarget": "关闭目标标签；主标签关闭需显式放开（§A.3）",
}

#: observer 角色额外拦截的方法（FR-2.6 / AC-8）：只读，不得驱动页面
OBSERVER_DENIED_METHODS: Final[frozenset[str]] = frozenset(
    {
        "Page.navigate",
        "Page.navigateToHistoryEntry",
        "Page.reload",
        "Page.setDocumentContent",
        "Page.setWebLifecycleState",
        "Target.activateTarget",
    }
)
#: observer 角色按前缀拦截的域（输入类）
OBSERVER_DENIED_PREFIXES: Final[tuple[str, ...]] = ("Input.",)


def parse_admin_allow(raw: Any) -> frozenset[str]:
    """把「逗号分隔字符串 / 可迭代对象」解析成方法名集合（非法值忽略）。"""
    if raw is None:
        return frozenset()
    if isinstance(raw, str):
        items: Iterable[Any] = raw.split(",")
    elif isinstance(raw, Iterable):
        items = raw
    else:
        return frozenset()
    return frozenset(str(item).strip() for item in items if str(item).strip())


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    """一次策略判定的结果（allow/deny + 可读原因 + 稳定 err_code）。"""

    allowed: bool
    method: str
    reason: str = ""
    err_code: str = ""
    hint: str = ""
    admin_only: bool = False

    @property
    def error_code(self) -> int:
        """CDP error code（被拦截时固定 -32601）。"""
        return POLICY_ERROR_CODE

    def message(self) -> str:
        """CDP error.message 文案（带方法名与原因，便于 AI 自我纠正）。"""
        if self.allowed:  # pragma: no cover - allow 分支不生成错误
            return ""
        detail = "：" + self.reason if self.reason else ""
        return "CDP 方法被实例策略拦截 " + self.method + detail

    def to_error(
        self,
        *,
        request_id: Any = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """生成 CDP error 帧（id 原样回填，连接不断）。"""
        error: dict[str, Any] = {
            "code": POLICY_ERROR_CODE,
            "message": self.message(),
            "data": {
                "err_code": CDP_POLICY_ERR_CODE,
                "method": self.method,
                "reason": self.reason,
                "hint": self.hint,
                "retriable": False,
                "admin_only": self.admin_only,
            },
        }
        payload: dict[str, Any] = {"id": request_id, "error": error}
        if session_id:
            payload["sessionId"] = session_id
        return payload


def policy_error_message(
    decision: PolicyDecision,
    *,
    request_id: Any = None,
    session_id: str | None = None,
) -> str:
    """把 PolicyDecision.to_error() 序列化成发给客户端的 JSON 文本。"""
    return json.dumps(
        decision.to_error(request_id=request_id, session_id=session_id),
        ensure_ascii=False,
    )


@dataclass(frozen=True, slots=True)
class CdpPolicy:
    """方法级 allow/deny 表 + 角色 + admin 白名单 + 多标签开关（不可变）。

    allow_multi_tab（P1 / FR-2.7 / FR-2.11）为 False 时维持 P0 单主标签：
    Target.createTarget 归入 admin 白名单；为 True 时放行，但 relay 会在把响应
    交回客户端前先给新标签下发 Emulation 与 init script，bootstrap 失败则关掉
    标签并保持拦截。
    """

    admin_allow: frozenset[str] = field(default_factory=frozenset)
    deny_extra: frozenset[str] = field(default_factory=frozenset)
    allow_multi_tab: bool = False

    # ------------------------------------------------------------------ 构造
    @classmethod
    def from_settings(
        cls, settings: Any = None, *, allow_multi_tab: bool | None = None
    ) -> CdpPolicy:
        """按 settings > 环境变量的顺序取白名单与多标签开关。"""
        raw = getattr(settings, "instance_cdp_admin_allow", None)
        if raw is None:
            raw = os.environ.get(ADMIN_ALLOW_ENV, "")
        if allow_multi_tab is None:
            allow_multi_tab = bool(getattr(settings, "instance_allow_multi_tab", False))
        return cls(admin_allow=parse_admin_allow(raw), allow_multi_tab=allow_multi_tab)

    def with_admin_allow(self, allow: Iterable[str] | str | None) -> CdpPolicy:
        """派生一份带额外白名单的策略（测试 / AI 调试入口用）。"""
        return CdpPolicy(
            admin_allow=self.admin_allow | parse_admin_allow(allow),
            deny_extra=self.deny_extra,
            allow_multi_tab=self.allow_multi_tab,
        )

    def with_multi_tab(self, allow: bool) -> CdpPolicy:
        """派生一份切换多标签开关的策略（relay 按 settings 派生时用）。"""
        return CdpPolicy(
            admin_allow=self.admin_allow,
            deny_extra=self.deny_extra,
            allow_multi_tab=bool(allow),
        )

    # ------------------------------------------------------------------ 判定
    def evaluate(
        self,
        method: str,
        *,
        role: str = "controller",
        params: Mapping[str, Any] | None = None,
        main_target_id: str | None = None,
        admin: bool = False,
    ) -> PolicyDecision:
        """判定一条 CDP 方法是否放行（被拦截不抛异常，只回 decision）。"""
        name = str(method or "").strip()
        if not name:
            return PolicyDecision(allowed=True, method=name)
        params = params or {}

        if name in self.deny_extra:
            return PolicyDecision(
                allowed=False,
                method=name,
                reason="该方法在本实例的额外禁用清单里",
                err_code=CDP_POLICY_ERR_CODE,
                hint="去掉 KUNKUN_INSTANCE_CDP_DENY 里的对应项后重试",
            )

        hard = DENIED_METHODS.get(name)
        if hard is not None:
            return PolicyDecision(
                allowed=False,
                method=name,
                reason=hard,
                err_code=CDP_POLICY_ERR_CODE,
                hint=(
                    "实例的 UA / 视口 / 时区 / 语言 / 地理位置由设备库统一注入，"
                    "请改用设备默认指纹；确需放开请让管理员配置 admin 白名单"
                ),
            )

        admin_only = ADMIN_ONLY_METHODS.get(name)
        if admin_only is not None:
            if name == "Target.closeTarget" and not self._closes_main_target(
                params, main_target_id
            ):
                return PolicyDecision(allowed=True, method=name, admin_only=True)
            if name == "Target.createTarget" and self.allow_multi_tab:
                # 多标签显式开启（KUNKUN_INSTANCE_ALLOW_MULTI_TAB=1）：放行，
                # 指纹一致性由 relay 的 bootstrap（Emulation + init script）兜住。
                return PolicyDecision(allowed=True, method=name)
            if admin or name in self.admin_allow:
                return PolicyDecision(allowed=True, method=name, admin_only=True)
            return PolicyDecision(
                allowed=False,
                method=name,
                reason=admin_only + "；默认拦截",
                err_code=CDP_POLICY_ERR_CODE,
                hint=self._admin_hint(name),
                admin_only=True,
            )

        if self._observer_blocked(name, role):
            return PolicyDecision(
                allowed=False,
                method=name,
                reason="observer 角色只读，不能发送输入或导航（FR-2.6）",
                err_code=CDP_POLICY_ERR_CODE,
                hint="需要点击 / 输入请用 role=controller 连接（同实例同时只允许一个 controller）",
            )

        return PolicyDecision(allowed=True, method=name)

    # ------------------------------------------------------------------ 内部
    @staticmethod
    def _admin_hint(name: str) -> str:
        """admin 白名单 / 多标签开关的可操作提示（写进 -32601 的 data.hint）。"""
        common = (
            "把方法名加入 "
            + ADMIN_ALLOW_ENV
            + "（逗号分隔，也可写进配置 instance_cdp_admin_allow），或用 admin token 连接；"
            "Playwright 的 page.add_init_script / context.add_init_script 走的正是 "
            "Page.addScriptToEvaluateOnNewDocument"
        )
        if name == "Target.createTarget":
            return (
                "P0 只允许主标签：设置 KUNKUN_INSTANCE_ALLOW_MULTI_TAB=1 后 relay 会先给"
                "新标签下发 Emulation（UA/视口/触摸/DPR）与 init script 再放行；"
                "临时调试也可以" + common
            )
        return "该方法属于 admin 白名单（附录 A.3）：" + common

    @staticmethod
    def _closes_main_target(params: Mapping[str, Any], main_target_id: str | None) -> bool:
        """Target.closeTarget 是否关的是主标签（缺 targetId 视为主标签）。"""
        target_id = params.get("targetId")
        if target_id is None:
            return True
        if not main_target_id:
            return True
        return str(target_id) == str(main_target_id)

    @staticmethod
    def _observer_blocked(name: str, role: str) -> bool:
        """observer 是否被该方法拦截（输入域 + 导航 / 切换类）。"""
        if str(role or "controller").strip().lower() != "observer":
            return False
        if name in OBSERVER_DENIED_METHODS:
            return True
        return any(name.startswith(prefix) for prefix in OBSERVER_DENIED_PREFIXES)
