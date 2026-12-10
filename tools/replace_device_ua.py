#!/usr/bin/env python3
"""简单替换加密设备配置里的 UA 文本。

示例：
    uv run python tools/replace_device_ua.py \
        --file js/DeviceDataEncode.json \
        --old 'MicroMessenger/8.0.70(0x18004639)' \
        --new 'MicroMessenger/8.0.70(0x18004634)' \
        --decode-output js/DeviceDataDecode.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from libs import jsonToEn  # noqa: E402


DEFAULT_BAD_UA = "MicroMessenger/8.0.70(0x18004639)"
DEFAULT_GOOD_UA = "MicroMessenger/8.0.70(0x18004634)"


def replace_text(value: Any, old: str, new: str) -> tuple[Any, int]:
    """递归替换 dict/list/string 中的文本，返回新值和替换次数。"""
    if isinstance(value, dict):
        total = 0
        result = {}
        for key, item in value.items():
            replaced_item, count = replace_text(item, old, new)
            result[key] = replaced_item
            total += count
        return result, total
    if isinstance(value, list):
        total = 0
        result = []
        for item in value:
            replaced_item, count = replace_text(item, old, new)
            result.append(replaced_item)
            total += count
        return result, total
    if isinstance(value, str):
        count = value.count(old)
        return value.replace(old, new), count
    return value, 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="替换加密设备配置里的 UA 文本")
    parser.add_argument("--file", type=Path, required=True, help="加密 JSON 文件路径")
    parser.add_argument("--old", default=DEFAULT_BAD_UA, help="需要匹配替换的旧文本")
    parser.add_argument("--new", default=DEFAULT_GOOD_UA, help="替换后的新文本")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写回")
    parser.add_argument(
        "--decode-output",
        type=Path,
        help="可选：同步输出一份解密后的 JSON，方便查看",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    data = jsonToEn.unCode(str(args.file))
    replaced, count = replace_text(data, args.old, args.new)

    if not args.dry_run:
        jsonToEn.enCode(str(args.file), replaced)
        if args.decode_output:
            args.decode_output.parent.mkdir(parents=True, exist_ok=True)
            args.decode_output.write_text(
                json.dumps(replaced, ensure_ascii=False, indent=2), encoding="utf-8"
            )

    print(
        json.dumps(
            {
                "file": str(args.file),
                "old": args.old,
                "new": args.new,
                "replacements": count,
                "dry_run": args.dry_run,
                "decode_output": str(args.decode_output) if args.decode_output else "",
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
