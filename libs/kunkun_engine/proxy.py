"""代理解析、连通性预检与出口 IP 查询（计划书 §4.3）。

把 libs/KunScan.py 里的 parse_proxy_server / proxy_uses_http /
proxy_can_connect_target_url / getProxyIP / _query_outbound_ip 平移到引擎：
纯 httpx / socket / 正则实现，不依赖 PySide6，可在无头进程直接调用。

GUI 侧（libs/KunScan.py）保留同名符号与薄委托，并把 httpx / chardet / logger
作为参数注入本模块，保证 tests/test_proxy_ip.py 对 KunScan.httpx /
KunScan.chardet 的 monkeypatch 继续生效。
"""

from __future__ import annotations

import os
import re
import socket
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import chardet
import httpx
from loguru import logger

from config.configs import (
    DEFAULT_PROXY_SCHEME,
    OUTBOUND_IP_QUERY_TIMEOUT_SECONDS,
    OUTBOUND_IP_QUERY_URL,
    OUTBOUND_IP_QUERY_USER_AGENT,
)

__all__ = [
    "get_proxy_ip",
    "is_valid_ip_port",
    "parse_proxy_server",
    "proxy_can_connect_target_url",
    "proxy_uses_http",
    "query_outbound_ip",
]


def parse_proxy_server(proxy, default_scheme=DEFAULT_PROXY_SCHEME):
    """返回 (scheme, host, port, playwright_server)。无协议的 ip:port 按 SOCKS5 代理处理。"""
    proxy_text = str(proxy or "").strip()
    if not proxy_text:
        return "", "", 0, ""
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", proxy_text):
        proxy_text = f"{default_scheme}://{proxy_text}"
    scheme, rest = proxy_text.split("://", 1)
    scheme = scheme.lower()
    if "@" in rest:
        rest = rest.rsplit("@", 1)[1]
    host_port = rest.split("/", 1)[0]
    if host_port.startswith("[") and "]" in host_port:
        host, _, port_text = host_port[1:].partition("]:")
    else:
        host, _, port_text = host_port.rpartition(":")
    return scheme, host, int(port_text), proxy_text


def proxy_uses_http(proxy):
    """代理是否为 http/https 协议（决定 Playwright 走 proxy 参数还是 Firefox prefs）。"""
    scheme, _, _, _ = parse_proxy_server(proxy)
    return scheme in {"http", "https"}


def is_valid_ip_port(input_str) -> bool:
    """判断字符串是否为严格的 ip:port 代理端点。"""
    pattern = re.compile(r"^(?:[0-9]{1,3}\.){3}[0-9]{1,3}:\d+$")
    return bool(pattern.match(str(input_str or "")))


def _socks5_can_connect(proxy_host, proxy_port, target_host, target_port, timeout=8):
    """用 SOCKS5 握手 + CONNECT 请求验证代理能否连到目标主机。"""
    sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    sock.settimeout(timeout)
    try:
        sock.sendall(b"\x05\x01\x00")
        greeting = sock.recv(2)
        if greeting != b"\x05\x00":
            return False, f"SOCKS5握手失败: {greeting!r}"
        host_bytes = str(target_host).encode("idna")
        request = (
            b"\x05\x01\x00\x03"
            + bytes([len(host_bytes)])
            + host_bytes
            + int(target_port).to_bytes(2, "big")
        )
        sock.sendall(request)
        response = sock.recv(10)
        if len(response) < 2:
            return False, f"SOCKS5响应过短: {response!r}"
        code = response[1]
        if code != 0:
            return False, f"SOCKS5无法连接目标，响应码=0x{code:02x}"
        return True, "SOCKS5目标连接正常"
    finally:
        sock.close()


def _http_proxy_can_connect(
    proxy_host, proxy_port, target_host, target_port, timeout=8
):
    """用 HTTP CONNECT 请求验证代理能否连到目标主机。"""
    sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    sock.settimeout(timeout)
    try:
        request = (
            f"CONNECT {target_host}:{target_port} HTTP/1.1\r\n"
            f"Host: {target_host}:{target_port}\r\n"
            "Proxy-Connection: Keep-Alive\r\n\r\n"
        ).encode("ascii", errors="ignore")
        sock.sendall(request)
        response = sock.recv(256)
        first_line = response.split(b"\r\n", 1)[0].decode("latin1", errors="ignore")
        if b" 200 " in response.split(b"\r\n", 1)[0]:
            return True, "HTTP代理CONNECT目标正常"
        return False, f"HTTP代理CONNECT失败: {first_line}"
    finally:
        sock.close()


def proxy_can_connect_target_url(proxy, target_url, timeout=8):
    """检查代理能否连通目标 URL（任务启动前的预检）。"""
    if not proxy:
        return False, "代理为空"
    try:
        scheme, proxy_host, proxy_port, _ = parse_proxy_server(proxy)
    except Exception as exc:
        return False, f"代理格式错误: {exc}"
    target = urlsplit(str(target_url))
    target_host = target.hostname
    if not target_host:
        return False, "目标URL缺少host"
    target_port = target.port or (443 if target.scheme == "https" else 80)
    try:
        if scheme in {"socks5", "socks"}:
            return _socks5_can_connect(
                proxy_host, proxy_port, target_host, target_port, timeout=timeout
            )
        if scheme in {"http", "https"}:
            return _http_proxy_can_connect(
                proxy_host, proxy_port, target_host, target_port, timeout=timeout
            )
        return False, f"不支持的代理协议: {scheme}"
    except Exception as exc:
        return False, f"代理目标连通性检测异常: {type(exc).__name__}: {exc}"


def query_outbound_ip(
    proxy=None,
    *,
    httpx_module: Any = None,
    logger: Any = logger,
):
    """查询当前出站 IP，返回 (outbound_ip, query_url)；失败返回 (None, query_url)。

    httpx_module 允许 GUI 侧注入 KunScan.httpx（默认取本模块 httpx），
    保证既有 monkeypatch 注入点继续生效。
    """
    client_module = httpx_module or httpx
    query_url = OUTBOUND_IP_QUERY_URL
    user_agent = OUTBOUND_IP_QUERY_USER_AGENT
    proxy_url = None
    if proxy:
        proxy_url = str(proxy)
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", proxy_url):
            proxy_url = f"{DEFAULT_PROXY_SCHEME}://{proxy_url}"

    logger.info("出口IP查询URL: {}", query_url)
    try:
        with client_module.Client(
            http2=False,
            follow_redirects=True,
            timeout=OUTBOUND_IP_QUERY_TIMEOUT_SECONDS,
            trust_env=False,
            proxy=proxy_url,
        ) as client:
            req = client.get(query_url, headers={"User-Agent": user_agent})
        req.raise_for_status()
        match = re.search(
            r"\b(?:(?:25[0-5]|2[0-4][0-9]|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4][0-9]|[01]?\d\d?)\b",
            req.text,
        )
        outbound_ip = match.group(0) if match else None
        logger.info("出口IP地址: {}", outbound_ip)
        return outbound_ip, query_url
    except Exception as e:
        logger.info("出口IP查询失败: {}", e)
        return None, query_url


def get_proxy_ip(
    proxy_url,
    t_path="",
    *,
    recursion_limit=5,
    current=0,
    validator: Callable[[str], bool] | None = None,
    httpx_module: Any = None,
    chardet_module: Any = None,
    logger: Any = logger,
):
    """解析代理入口：ip:port 直接返回，代理 API 则请求文本并抽取 ip:port。

    返回 (proxy, real_ip, export_type, operator)；失败返回 (False, False, False, False)。
    参数注入 httpx / chardet / is_valid_ip_port / logger，便于 GUI 与单测替换。
    """
    client_module = httpx_module or httpx
    detect_module = chardet_module or chardet
    validate = validator or is_valid_ip_port

    if recursion_limit <= 0:
        logger.info("Error: Recursion limit exceeded")
        return False, False, False, False

    header = {
        "User-Agent": OUTBOUND_IP_QUERY_USER_AGENT,
    }

    proxy_url = str(proxy_url)
    if validate(proxy_url):
        real_ip, query_url = query_outbound_ip(
            proxy_url, httpx_module=client_module, logger=logger
        )
        logger.info("代理地址： {}", proxy_url)
        logger.info("出口IP归属查询URL: {}", query_url)
        logger.info("出口IP地址: {}", real_ip)
        return proxy_url, real_ip, None, None

    try:
        with client_module.Client(
            http2=False, follow_redirects=True, timeout=15.0, trust_env=False
        ) as client:
            req = client.get(proxy_url, headers=header)

        logger.info(f"请求状态码: {req.status_code} ")
        req.raise_for_status()

        content = req.content
        if not content:
            logger.info("Error: 接口返回内容为空")
            return False, False, False, False

        det = detect_module.detect(content)
        encoding = det["encoding"] if det["encoding"] else "utf-8"
        res = content.decode(encoding, errors="ignore")

    except client_module.HTTPStatusError as e:
        logger.info(
            f"服务器错误码: {e.response.status_code} (可能是请求太快被拦截)"
        )
        return False, False, False, False
    except client_module.RequestError as e:
        logger.info(f"网络连接断开或超时: {e}")
        return False, False, False, False
    except Exception as e:
        logger.info(f"其他异常: {e}")
        return False, False, False, False

    pattern = r"\b(?:(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.){3}(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\:(?:[0-9]|[1-9]\d{1,3}|[1-5]\d{4}|6[0-4]\d{3}|65[0-4]\d{2}|655[0-2]\d|6553[0-5])\b"

    proxy = re.findall(pattern, res)

    logger.info("{} {}", "proxy:", proxy)

    logger.info("*************代理IP****************")
    if not proxy:
        logger.info("ERROR: proxy is Null")
        return False, False, False, False
    logger.info("{} {}", "代理地址：", proxy[0])

    try:
        real_ip, query_url = query_outbound_ip(
            proxy[0], httpx_module=client_module, logger=logger
        )
        export_type, operator = None, None

        logger.info("出口IP归属查询URL: {}", query_url)
        logger.info("出口IP地址: {}", real_ip)
        data = f"""
-----------------------------
Start {current}
Proxy: {proxy[0]}
OutboundIPQueryURL: {query_url}
ExitIP: {real_ip}
"""
        if t_path:
            filepath = os.path.join(t_path, "networkLog.txt")
            with open(filepath, "a+") as file:
                file.write(data)

    except Exception as e:
        logger.info(e)
        return proxy[0], False, False, False

    return proxy[0], real_ip, export_type, operator
