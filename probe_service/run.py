"""探针服务独立运行启动脚本。"""

from __future__ import annotations

import socket
import sys
from pathlib import Path

# 确保项目根路径加入 sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import uvicorn
from probe_service.config import SERVER_HOST, SERVER_PORT


def get_local_lan_ip() -> str:
    """获取本机局域网 IP 地址，便于移动端真机访问。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def print_banner(host: str, port: int, lan_ip: str) -> None:
    print("=" * 66)
    print(" 🚀 KunKun 设备指纹与浏览器环境探针服务 (Probe Service)")
    print("=" * 66)
    print(f" • 本地采集页面 : http://localhost:{port}/")
    print(f" • 手机真机页面 : http://{lan_ip}:{port}/")
    print(f" • 控制看板管理 : http://localhost:{port}/dashboard")
    print(f" • 接口在线文档 : http://localhost:{port}/docs")
    print("-" * 66)
    print(" 💡 提示：在手机微信、Soul、QQ、抖音等 App 内发送并打开手机真机链接，")
    print("    即可全自动采集真实内嵌 Webview 特征与 JSBridge 注入对象！")
    print("=" * 66)


def main() -> None:
    lan_ip = get_local_lan_ip()
    print_banner(SERVER_HOST, SERVER_PORT, lan_ip)

    uvicorn.run(
        "probe_service.main:app",
        host=SERVER_HOST,
        port=SERVER_PORT,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()
