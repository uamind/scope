"""探针服务配置模块。"""

from __future__ import annotations

import os
from pathlib import Path

# 根目录与数据目录
BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

# 存储路径
DB_PATH = DATA_DIR / "probe_samples.db"
STATIC_DIR = BASE_DIR / "static"

# 服务端监听参数
SERVER_HOST = os.getenv("PROBE_HOST", "0.0.0.0")
SERVER_PORT = int(os.getenv("PROBE_PORT", "8088"))

# KunKun 设备配置文件路径
KUNKUN_DECODE_FILE = PROJECT_ROOT / "DeviceDataDecode.json"
