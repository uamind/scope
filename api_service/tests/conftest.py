"""api_service 测试的公共环境夹具（只处理运行环境，不改被测代码）。

背景（真实踩到的坑）：httpx 0.28 在 trust_env=True 时会把 NO_PROXY 的每一项
解析成 URLPattern；带方括号的 IPv6（例如 [::1]）会让 httpx.Client(...) 直接抛
InvalidURL: Invalid port: ':1]'。这会让**既有**的 httpx / Playwright 用例在
特定 shell（本机 NO_PROXY 含 [::1]）里集体失败，与被测代码无关，也会把
test_api_browsers 这类新用例的通过/失败判断带偏。

本夹具在测试进程里去掉 NO_PROXY 里带方括号的条目（语义等价于「这些主机不走
代理」），不修改任何断言，也不影响需要显式设置代理环境的用例（它们用
monkeypatch.setenv 自己设）。
"""

from __future__ import annotations

import os

import pytest

#: 可能被继承的环境变量（大小写两种写法都会被 httpx 读取）
NO_PROXY_ENVS = ("NO_PROXY", "no_proxy")


def sanitize_no_proxy(environ: dict[str, str]) -> None:
    """去掉 NO_PROXY 中 httpx 解析不了的条目（带方括号的 IPv6）。"""
    for name in NO_PROXY_ENVS:
        raw = environ.get(name)
        if not raw:
            continue
        items = [item for item in raw.split(",") if item.strip() and "[" not in item]
        environ[name] = ",".join(items)


@pytest.fixture(autouse=True, scope="session")
def _normalize_proxy_env() -> None:
    """会话级：清理 NO_PROXY（见模块 docstring），避免环境问题污染测试结论。"""
    sanitize_no_proxy(os.environ)
