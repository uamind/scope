#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

uv sync
source .venv/bin/activate
pyinstaller \
  --name scope-device-manager \
  --windowed \
  --onefile \
  --icon img/logo.ico \
  --add-data=js/DeviceDataDecode.json:js \
  --add-data=js/DeviceDataEncode.json:js \
  main_device_manager.py
