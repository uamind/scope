#!/usr/bin/env python3
"""把 specs/ 编译成两个可分发产物：

1) 远端规格包（full）——推送到独立 git 仓库 scope-device-specs：
   manifest.json + 分片机型 + 壳文法 + 版本池 + schema
2) 客户端种子包（seed）——打进 APK / 桌面发行物：
   manifest.seed.json + 精选机型 + 壳文法 + 版本池

两个产物共用同一份 manifest 契约，客户端只认 manifest，不认目录布局。

用法：
    uv run python tools/build_spec_pack.py \
        --out dist/spec-pack --seed-out dist/spec-seed \
        --seed-count 24 --shards 16 --data-version 2026.11.30.1

签名（可选，CI 用）：
    --sign-key /path/to/ec-p256-private.pem --key-id specs-2026

注意：不加 --skip-remote 时会同时重建 --out（默认 dist/spec-pack）。
只更新种子包时加 --skip-remote，别顺手把 dist/ 的既有产物覆盖掉。

校验（CI 用，只读不写）——把种子包重新生成到临时目录，与现有产物逐字节比对：
    uv run python tools/build_spec_pack.py --check --seed-out android/app/src/main/assets/spec-seed
不一致时退出 1，并在 stderr 标出缺文件 / 多文件 / 内容不一致的具体路径。
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PACK_SCHEMA_VERSION = 1
DATASET = "scope-device-specs"
CST = timezone(timedelta(hours=8))
SHELL_APPS = ("wechat", "qq", "browser", "webview", "soul")
PLATFORMS = ("android", "ios")

#: 种子机型优先覆盖的厂商（大小写不敏感）。轮转取每家的高端机，保证列表不偏科。
SEED_VENDOR_PRIORITY = (
    "Xiaomi", "HUAWEI", "HONOR", "OPPO", "vivo", "Samsung",
    "realme", "OnePlus", "Google", "Motorola", "Nothing", "Sony",
    "ZTE", "nubia", "Meizu", "Lenovo", "ASUS", "Tecno", "Infinix",
)

#: 必进种子的机型（UI 默认预设、文档示例都指向它们）。
DEFAULT_PINS = ("android:xiaomi:23127pn0cc", "android:xiaomi:2106118c")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for lineno, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:  # 构建期直接失败，不带病发布
                raise SystemExit(f"{path}:{lineno} 不是合法 JSON：{exc}") from exc
            if not isinstance(row, dict) or "id" not in row:
                raise SystemExit(f"{path}:{lineno} 缺 id 字段")
            rows.append(row)
    return rows


def variants_of(model: dict[str, Any]) -> int:
    variants = (model.get("os") or {}).get("variants") or []
    return len(variants) if isinstance(variants, list) else 0


def max_sdk(model: dict[str, Any]) -> int:
    values = [
        int(v.get("sdk_int") or 0)
        for v in (model.get("os") or {}).get("variants") or []
        if isinstance(v, dict)
    ]
    return max(values) if values else 0


def bucket_of(model_id: str, shards: int) -> int:
    """按 id 的 sha256 前缀分桶：同一机型永远落在同一分片，分片大小近似均衡。"""
    return int(sha256_hex(model_id.encode("utf-8"))[:8], 16) % shards


def dump_json(path: Path, payload: Any) -> bytes:
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


def dump_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = b"".join(
        (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        for row in rows
    )
    path.write_bytes(data)
    return data


def file_entry(root: Path, path: Path, *, kind: str, platform: str | None = None,
               records: int | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    data = path.read_bytes()
    entry: dict[str, Any] = {
        "path": path.relative_to(root).as_posix(),
        "kind": kind,
        "bytes": len(data),
        "sha256": sha256_hex(data),
    }
    if platform is not None:
        entry["platform"] = platform
    if records is not None:
        entry["records"] = records
    if extra:
        entry.update(extra)
    return entry


def pick_seed(models: list[dict[str, Any]], pinned: tuple[str, ...], count: int) -> list[dict[str, Any]]:
    by_id = {m["id"]: m for m in models}
    seed: list[dict[str, Any]] = []
    seen: set[str] = set()

    for model_id in pinned:
        model = by_id.get(model_id)
        if model is not None and model_id not in seen:
            seed.append(model)
            seen.add(model_id)

    def displayable(model: dict[str, Any]) -> bool:
        identity = model.get("identity") or {}
        manufacturer = str(identity.get("manufacturer") or "").strip()
        marketname = str(identity.get("marketname") or "").strip()
        return bool(marketname) and manufacturer.casefold() not in {"", "unknown"}

    # 种子会直接出现在机型列表里：优先选有市场名、厂商已知的记录。
    candidates = [m for m in models if displayable(m)]
    if len(candidates) < count:
        candidates = models

    groups: dict[str, list[dict[str, Any]]] = {}
    for model in candidates:
        manufacturer = ((model.get("identity") or {}).get("manufacturer") or "Unknown")
        groups.setdefault(manufacturer.casefold(), []).append(model)

    def rank(manufacturer_key: str) -> tuple[int, str]:
        for index, name in enumerate(SEED_VENDOR_PRIORITY):
            if name.casefold() == manufacturer_key:
                return (index, manufacturer_key)
        return (len(SEED_VENDOR_PRIORITY), manufacturer_key)

    ordered = sorted(groups, key=rank)
    for key in ordered:
        groups[key].sort(key=lambda m: (-max_sdk(m), m["id"]))

    cursor = 0
    while len(seed) < count:
        progressed = False
        for key in ordered:
            if len(seed) >= count:
                break
            bucket = groups[key]
            if cursor < len(bucket):
                model = bucket[cursor]
                if model["id"] not in seen:
                    seed.append(model)
                    seen.add(model["id"])
                    progressed = True
        cursor += 1
        if not progressed:
            break
    return seed


def git_commit() -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return None
    commit = out.stdout.strip()
    return commit or None


def sign_manifest(manifest_bytes: bytes, key_path: Path, key_id: str) -> str:
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    except ImportError as exc:  # pragma: no cover - 仅 CI 需要
        raise SystemExit("签名需要 cryptography：uv add --dev cryptography") from exc

    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise SystemExit("签名私钥必须是 EC P-256")
    der = key.sign(manifest_bytes, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return json.dumps(
        {"alg": "ecdsa-p256-sha256", "key_id": key_id, "value": base64.b64encode(raw).decode("ascii")},
        ensure_ascii=False,
    ) + "\n"



def write_repo_docs(out_root: Path, manifest: dict[str, Any]) -> None:
    """给远端仓库补 README / CHANGELOG / SHA256SUMS，让数据仓库本身可读可校验。"""
    counts = manifest["counts"]
    readme = f"""# SCOPE device specs

SCOPE 巡界的机型规格数据仓库。桌面端与 Android APK 共用同一份 manifest 拉取更新；
客户端只读，写入只发生在本仓库的 PR 流程里。

## 当前数据

| 项 | 值 |
|---|---|
| data_version | {manifest['data_version']} |
| models | {counts['models']}（Android {counts['models_android']} / iOS {counts['models_ios']}） |
| variants | {counts['variants']}（Android {counts['variants_android']} / iOS {counts['variants_ios']}） |
| shells | {counts['shells']} 条，覆盖 5 个 App |
| files | {len(manifest['files'])} 个 |

## 目录

- `manifest.json`：客户端唯一入口，列出每个文件的 `sha256` / `bytes` / `records`。
- `manifest.sig`：ECDSA P-256 分离签名，覆盖 `manifest.json` 的原始字节（CI 生成）。
- `models/android/NN.jsonl`：16 个分片，按 `sha256(model.id)` 前缀分桶。
- `shells/`、`versions/`：UA 壳文法与各 App 版本池。
- `schema/`：机型 / 壳 / 版本池的 JSON Schema。
- `SHA256SUMS`：所有数据文件的摘要，`sha256sum -c SHA256SUMS` 可直接校验。

## 客户端怎么拉

1. `GET <base>/manifest.json`（带 `If-None-Match`）。
2. 比较 `data_version`，只下载 `files[].sha256` 变化的文件。
3. 校验 sha256 → 验签 → 落盘 → 原子切换。

镜像只需同步仓库内容；客户端支持 jsDelivr / Gitee raw / 自建对象存储。

## 怎么发布新版本

1. 改 `models/` 或 `shells/`、`versions/`，每条记录必须带 `sources` 与 `evidence`。
2. 跑校验（schema + 跨字段不变量）。
3. 生成新 manifest 并签名：

```bash
uv run python tools/build_spec_pack.py --data-version 2026.12.01.1 --out .
```

4. 打 tag `spec-<data_version>`，附整包 `spec-pack.tar.zst` 到 Release。
"""
    (out_root / "README.md").write_text(readme, encoding="utf-8")

    changelog = f"""# CHANGELOG

## {manifest['data_version']} · {manifest['generated_at'][:10]}

- 首次发布：{counts['models']} 机型 / {counts['variants']} 变体，{counts['shells']} 个壳，{counts['version_pools']} 个版本池。
- manifest schema_version={manifest['schema_version']}，min_client android={manifest['min_client']['android_version_code']}。
"""
    (out_root / "CHANGELOG.md").write_text(changelog, encoding="utf-8")

    sums = []
    for item in manifest["files"]:
        sums.append(f"{item['sha256']}  {item['path']}")
    (out_root / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="utf-8")


def build_pack(
    *,
    specs_root: Path,
    out_root: Path,
    kind: str,
    data_version: str,
    shards: int,
    seed_count: int,
    pinned: tuple[str, ...],
    channel: str,
    sign_key: Path | None,
    key_id: str,
    generated_at: str | None = None,
    source_commit: str | None = None,
) -> dict[str, Any]:
    if out_root.exists():
        shutil.rmtree(out_root)
    out_root.mkdir(parents=True)

    models: dict[str, list[dict[str, Any]]] = {}
    for platform in PLATFORMS:
        path = specs_root / "models" / f"{platform}.jsonl"
        models[platform] = read_jsonl(path) if path.exists() else []

    if kind == "seed":
        # 种子包只覆盖目标平台：APK 只吃 android，桌面端随包数据另行决定。
        models["android"] = pick_seed(models["android"], pinned, seed_count)
        models["ios"] = []

    files: list[dict[str, Any]] = []
    totals: dict[str, int] = {"models": 0, "variants": 0}
    per_platform: dict[str, dict[str, int]] = {}

    for platform, rows in models.items():
        if not rows:
            continue
        if kind == "full" and platform == "android":
            buckets: dict[int, list[dict[str, Any]]] = {i: [] for i in range(shards)}
            for row in rows:
                buckets[bucket_of(row["id"], shards)].append(row)
            for index in sorted(buckets):
                shard_rows = sorted(buckets[index], key=lambda m: m["id"])
                if not shard_rows:
                    continue
                rel = Path("models") / platform / f"{index:02x}.jsonl"
                dump_jsonl(out_root / rel, shard_rows)
                files.append(file_entry(out_root, out_root / rel, kind="models",
                                        platform=platform, records=len(shard_rows)))
        else:
            rel = (Path("models") / platform / "seed.jsonl") if kind == "seed" else (Path("models") / platform / "all.jsonl")
            rows = sorted(rows, key=lambda m: m["id"])
            dump_jsonl(out_root / rel, rows)
            files.append(file_entry(out_root, out_root / rel, kind="models",
                                    platform=platform, records=len(rows)))
        totals["models"] += len(rows)
        totals["variants"] += sum(variants_of(row) for row in rows)
        per_platform[platform] = {
            "models": len(rows),
            "variants": sum(variants_of(row) for row in rows),
        }

    shell_count = 0
    for app in SHELL_APPS:
        source = specs_root / "shells" / f"{app}.json"
        if not source.exists():
            continue
        document = json.loads(source.read_text(encoding="utf-8"))
        shells = document.get("shells") or []
        shell_count += len(shells)
        target = out_root / "shells" / f"{app}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        files.append(file_entry(out_root, target, kind="shells", records=len(shells),
                                extra={"app": app}))

        version_source = specs_root / "versions" / f"{app}.json"
        if version_source.exists():
            version_doc = json.loads(version_source.read_text(encoding="utf-8"))
            pool = ((version_doc.get("android") or {}).get("pool")) or []
            target_version = out_root / "versions" / f"{app}.json"
            target_version.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(version_source, target_version)
            files.append(file_entry(out_root, target_version, kind="versions", records=len(pool),
                                    extra={"app": app}))

    for schema_name in ("model.schema.json", "shell.schema.json", "version.schema.json"):
        source = specs_root / "schema" / schema_name
        if not source.exists():
            continue
        target = out_root / "schema" / schema_name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        files.append(file_entry(out_root, target, kind="schema"))

    files.sort(key=lambda item: item["path"])
    manifest: dict[str, Any] = {
        "schema_version": PACK_SCHEMA_VERSION,
        "dataset": DATASET,
        "kind": kind,
        "channel": channel,
        "data_version": data_version,
        "generated_at": generated_at or datetime.now(CST).replace(microsecond=0).isoformat(),
        "generator": "tools/build_spec_pack.py",
        "source": {"repo": "SCOPE/kunkun",
                   "commit": source_commit if source_commit is not None else git_commit()},
        "format": {"models": "jsonl", "shells": "json", "versions": "json", "compression": "none"},
        "hash": "sha256-of-raw-bytes",
        "counts": {
            "models": totals["models"],
            "variants": totals["variants"],
            "models_android": per_platform.get("android", {}).get("models", 0),
            "models_ios": per_platform.get("ios", {}).get("models", 0),
            "variants_android": per_platform.get("android", {}).get("variants", 0),
            "variants_ios": per_platform.get("ios", {}).get("variants", 0),
            "shells": shell_count,
            "version_pools": len([f for f in files if f["kind"] == "versions"]),
        },
        "shards": {"models_android": shards} if kind == "full" else {},
        "min_client": {"android_version_code": 10000, "desktop_version": "3.0.0"},
        "files": files,
    }

    manifest_name = "manifest.seed.json" if kind == "seed" else "manifest.json"
    payload = dump_json(out_root / manifest_name, manifest)
    if sign_key is not None:
        signature = sign_manifest(payload, sign_key, key_id)
        (out_root / (manifest_name.replace(".json", ".sig"))).write_text(signature, encoding="utf-8")

    if kind == "full":
        write_repo_docs(out_root, manifest)

    return manifest


def iter_files(root: Path) -> dict[str, Path]:
    """目录下的文件清单（相对路径 -> Path）。跳过 .sig：ECDSA 每次签名都不一样。"""
    return {
        path.relative_to(root).as_posix(): path
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.suffix != ".sig" and path.name != ".DS_Store"
    }


def compare_trees(expected: Path, actual: Path) -> list[str]:
    """逐字节比对两个目录，返回问题列表；空列表表示完全一致。"""
    problems: list[str] = []
    expected_files = iter_files(expected)
    actual_files = iter_files(actual)
    for name in sorted(set(expected_files) - set(actual_files)):
        problems.append(f"缺少文件：{name}")
    for name in sorted(set(actual_files) - set(expected_files)):
        problems.append(f"多余文件：{name}")
    for name in sorted(set(expected_files) & set(actual_files)):
        left = expected_files[name].read_bytes()
        right = actual_files[name].read_bytes()
        if left == right:
            continue
        problems.append(
            f"内容不一致：{name}"
            f"（生成器 {len(left)}B/{sha256_hex(left)[:12]}，现有 {len(right)}B/{sha256_hex(right)[:12]}）"
        )
    return problems


def check_seed(args: argparse.Namespace, pinned: tuple[str, ...]) -> int:
    """把种子包重新生成到临时目录，与 --seed-out 现有内容逐字节比对。

    比对前用现有 manifest.seed.json 里的 data_version / generated_at / source.commit
    把「生成环境信息」钉住，否则换一天或多一个提交就会误报不一致。只读目标目录，不写 dist/。
    """
    target = args.seed_out
    manifest_path = target / "manifest.seed.json"
    if not manifest_path.is_file():
        print(f"::error::{manifest_path} 不存在：先跑一次生成再校验", file=sys.stderr)
        return 1
    try:
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"::error::{manifest_path} 不是合法 JSON：{exc.msg}", file=sys.stderr)
        return 1

    data_version = str(existing.get("data_version") or "")
    if not data_version.startswith("seed-"):
        print(f"::error::{manifest_path} 的 data_version={data_version!r} 缺少 seed- 前缀", file=sys.stderr)
        return 1

    counts = existing.get("counts") or {}
    seed_count = counts.get("models_android")
    if not isinstance(seed_count, int) or seed_count <= 0:
        seed_count = args.seed_count

    tmp_root = Path(tempfile.mkdtemp(prefix="spec-seed-check-"))
    try:
        build_pack(
            specs_root=args.specs, out_root=tmp_root, kind="seed",
            data_version=data_version, shards=args.shards, seed_count=seed_count,
            pinned=pinned, channel=existing.get("channel") or args.channel,
            sign_key=None, key_id=args.key_id,
            generated_at=existing.get("generated_at"),
            source_commit=(existing.get("source") or {}).get("commit"),
        )
        generated = iter_files(tmp_root)
        file_count = len(generated)
        problems = compare_trees(tmp_root, target)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    if problems:
        print(f"FAIL  {target}  与生成器输出不一致（{len(problems)} 处）：", file=sys.stderr)
        for item in problems:
            print(f"  ::error::{item}", file=sys.stderr)
        print(
            f"  修法：python tools/build_spec_pack.py --skip-remote --seed-out {target}",
            file=sys.stderr,
        )
        return 1

    print(f"OK  {target}  与生成器输出逐字节一致（{file_count} 个文件，data_version={data_version}）")
    return 0


def summarize(manifest: dict[str, Any], out_root: Path, manifest_name: str) -> None:
    files = manifest["files"]
    data_bytes = sum(f["bytes"] for f in files)
    manifest_bytes = (out_root / manifest_name).stat().st_size
    print(f"\n{out_root}  ({manifest['kind']} · {manifest['data_version']})")
    c = manifest["counts"]
    print(f"  models={c['models']} (android {c['models_android']} / ios {c['models_ios']}) "
          f"variants={c['variants']} shells={c['shells']} pools={c['version_pools']}")
    print(f"  files={len(files)} data={data_bytes / 1024:.1f} KB manifest={manifest_bytes / 1024:.1f} KB")
    for item in sorted(files, key=lambda f: -f["bytes"])[:3]:
        print(f"  · {item['path']} {item['bytes'] / 1024:.1f} KB")
    total_gz = 0
    for item in files:
        if item["kind"] != "models":
            continue
        raw = (out_root / item["path"]).read_bytes()
        total_gz += len(gzip.compress(raw, 9))
    print(f"  models gzip total ≈ {total_gz / 1024:.1f} KB")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--specs", type=Path, default=Path("specs"), help="specs 根目录")
    parser.add_argument("--out", type=Path, default=Path("dist/spec-pack"), help="远端全量包输出目录")
    parser.add_argument("--seed-out", type=Path, default=Path("dist/spec-seed"), help="种子包输出目录")
    parser.add_argument("--shards", type=int, default=16, help="android 机型分片数（2 的幂）")
    parser.add_argument("--seed-count", type=int, default=24, help="种子包机型条数")
    parser.add_argument("--data-version", default=None, help="形如 2026.11.30.1；默认取当天")
    parser.add_argument("--channel", default="stable", choices=("stable", "beta"))
    parser.add_argument("--pin", default=",".join(DEFAULT_PINS), help="必进种子的机型 id，逗号分隔")
    parser.add_argument("--sign-key", type=Path, default=None, help="EC P-256 私钥 PEM")
    parser.add_argument("--key-id", default="specs-2026")
    parser.add_argument("--skip-remote", action="store_true", help="只出种子包")
    parser.add_argument("--check", action="store_true",
                        help="只校验种子包：重新生成到临时目录，与 --seed-out 现有内容逐字节比对（不写 dist/）")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    data_version = args.data_version or datetime.now(CST).strftime("%Y.%m.%d.1")
    pinned = tuple(part.strip() for part in args.pin.split(",") if part.strip())

    if args.check:
        return check_seed(args, pinned)

    if not args.skip_remote:
        remote = build_pack(
            specs_root=args.specs, out_root=args.out, kind="full",
            data_version=data_version, shards=args.shards, seed_count=args.seed_count,
            pinned=pinned, channel=args.channel, sign_key=args.sign_key, key_id=args.key_id,
        )
        summarize(remote, args.out, "manifest.json")

    seed = build_pack(
        specs_root=args.specs, out_root=args.seed_out, kind="seed",
        data_version=f"seed-{data_version}", shards=args.shards, seed_count=args.seed_count,
        pinned=pinned, channel=args.channel, sign_key=args.sign_key, key_id=args.key_id,
    )
    summarize(seed, args.seed_out, "manifest.seed.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
