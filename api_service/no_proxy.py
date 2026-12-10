"""NO_PROXY 归一：让 httpx 在「含方括号 IPv6」的环境里也能建 client（t18 / t23）。

背景（真机踩过，两个生产入口都中过）
------------------------------------

httpx 0.28 在 trust_env=True 时会把 NO_PROXY 的每一项解析成 URLPattern；带方括号的
IPv6（[::1] / [2001:db8::1]）会让 httpx.Client(...) / httpx.AsyncClient(...) 在
**建对象阶段**就抛 InvalidURL: Invalid port: ':1]'：

- api_service/events.py 的 webhook 投递 —— 一次都投不出去；
- api_service/mcp_server.py 的 build_http_client —— MCP server 启动路径直接起不来，
  20 个工具全部不可用（这才把它从「小坑」升级成「必须修」）。

为什么不是「把 trust_env 关掉」
------------------------------

企业出网往往依赖系统代理（HTTPS_PROXY 等），一关了之会把 MCP 到远端的能力一起关掉。
正确做法是**只删 httpx 自己都解析不了的条目**：合法条目（localhost / 127.0.0.1 /
::1 裸写 / 10.0.0.8/8 / *.local / example.com:8080）逐字保留，顺序也不变。

为什么单独成模块
----------------

同一个坑已经踩过两次（T18 修 webhook 与实例探活，T23 修 MCP 启动路径），实现只能有一份。
本模块是纯函数：不 import api_service 其它模块、不做 IO、environ 可注入；events.py 通过
re-export 保留 _sanitize_no_proxy 旧名，既有测试与调用点不受影响。

调用时机与一个反直觉事实
------------------------

必须在**建 client 之前**调用。httpx 传自定义 transport 时不会构建代理表——
这正是旧 MockTransport 用例从未暴露该坑的原因：只有生产路径（transport=None）
会真正去解析 NO_PROXY 并在构造阶段抛错。
"""

from __future__ import annotations

import os
from collections.abc import MutableMapping
from typing import Final

from loguru import logger

__all__ = ["NO_PROXY_ENVS", "sanitize_no_proxy"]

#: httpx 读取的两个 NO_PROXY 变量（大小写两种写法都会生效）
NO_PROXY_ENVS: Final[tuple[str, ...]] = ("NO_PROXY", "no_proxy")

#: 会让 httpx 的 URLPattern 解析失败的标记：方括号 IPv6 字面量
_UNSUPPORTED_MARKER: Final[str] = "["


def sanitize_no_proxy(
    environ: MutableMapping[str, str] | None = None,
) -> tuple[str, ...]:
    """把 NO_PROXY / no_proxy 里 httpx 无法解析的条目（含方括号的 IPv6）过滤掉。

    纯函数：只改传入的映射（默认 os.environ），不读写文件、不发网络请求；
    幂等：已归一的环境再调一次返回空元组，内容不变。

    参数：
        environ：待归一的映射，默认进程环境；测试可注入普通 dict。

    返回：
        被改写的变量名元组（按 NO_PROXY_ENVS 顺序；没改写就是空元组）。
    """
    source = os.environ if environ is None else environ
    changed: list[str] = []
    for name in NO_PROXY_ENVS:
        raw = source.get(name)
        if not raw:
            continue
        items = [item for item in str(raw).split(",") if item.strip()]
        kept = [item for item in items if _UNSUPPORTED_MARKER not in item]
        if len(kept) == len(items):
            continue
        dropped = [item for item in items if _UNSUPPORTED_MARKER in item]
        source[name] = ",".join(kept)
        changed.append(name)
        logger.debug(
            "NO_PROXY 归一：{} 里 httpx 无法解析的条目已移除 {}（保留 {} 项）",
            name,
            ",".join(dropped),
            len(kept),
        )
    return tuple(changed)
