#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

uv sync
source .venv/bin/activate
pyinstaller kunkun.spec
